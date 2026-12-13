/**
 * godesia-guard — vigilante de gasto de la cuenta de Cloudflare.
 *
 * El usuario no quiere pagar NUNCA más que los 5 $/mes de Workers Paid. Cloudflare
 * solo tiene tope duro para Workers y Durable Objects (spend policies de cuenta a
 * 0,01 $, ya creadas). R2, D1, KV, Queues y Containers no se pueden bloquear, así
 * que este Worker, una vez al día (cron) o a petición:
 *   1. Lee el estado de las spend policies (gasto facturable del ciclo).
 *   2. Lee por GraphQL el uso del ciclo de TODA la cuenta, por producto.
 *   3. Lo compara con lo incluido en el plan y decide un nivel:
 *        ok    → todo por debajo del 65 %
 *        warn  → algún producto ≥ 65 %
 *        stop  → algún producto sin tope ≥ 80 %, o cualquier gasto facturable > 0
 *   4. Guarda el resultado en KV (`status`). Godesia lo consulta antes de lanzar un
 *      trabajo de contenedor: con `jobs_allowed: false` no lanza nada.
 *   5. Avisa por email (Resend) cuando el nivel sube, y cada día mientras sea `stop`.
 *
 * Rutas (cabecera `x-guard-token` = secreto GUARD_TOKEN):
 *   GET /status  → último resultado guardado
 *   GET /run     → ejecuta la comprobación ahora
 *
 * Secretos: CF_API_TOKEN (solo lectura: Account Analytics + Billing),
 *           GUARD_TOKEN, RESEND_API_KEY (opcional: sin él no hay email).
 */

// Lo incluido en Workers Paid, por ciclo de facturación.
const INCLUDED = {
  workers_requests: 10e6,
  workers_cpu_ms: 30e6,
  do_requests: 1e6,
  do_duration_gbs: 400e3,
  r2_storage_gb: 10,
  r2_class_a: 1e6,
  r2_class_b: 10e6,
  d1_rows_read: 25e9,
  d1_rows_written: 50e6,
  d1_storage_gb: 5,
  kv_reads: 10e6,
  kv_writes: 1e6,
  queues_ops: 1e6,
  containers_mem_gib_h: 25,
  containers_vcpu_min: 375,
  containers_disk_gb_h: 200,
  containers_egress_gb: 1000,
};

// Productos con tope duro (spend policy): solo informan, no paran trabajos.
const CAPPED = new Set(['workers_requests', 'workers_cpu_ms', 'do_requests', 'do_duration_gbs']);

const WARN = 0.65;   // el usuario pidió subirlo del 50 al 65 % (13-dic-2026)
const STOP = 0.8;

const R2_FREE_OPS = new Set(['DeleteObject', 'DeleteObjects', 'DeleteBucket', 'AbortMultipartUpload']);
const R2_CLASS_A = new Set([
  'ListBuckets', 'PutBucket', 'ListObjects', 'PutObject', 'CopyObject', 'CompleteMultipartUpload',
  'CreateMultipartUpload', 'UploadPart', 'UploadPartCopy', 'ListMultipartUploads', 'ListParts',
  'PutBucketEncryption', 'PutBucketCors', 'PutBucketLifecycleConfiguration', 'LifecycleStorageTierTransition',
]);

const API = 'https://api.cloudflare.com/client/v4';

async function cf(env, path, init = {}) {
  const r = await fetch(API + path, {
    ...init,
    headers: { Authorization: `Bearer ${(env.CF_API_TOKEN || '').trim()}`, 'Content-Type': 'application/json', ...(init.headers || {}) },
  });
  return r.json();
}

/** Ciclo de facturación y gasto facturable, desde las spend policies. */
async function billing(env) {
  const d = await cf(env, `/accounts/${env.ACCOUNT_ID}/billing/spend-policies`);
  if (!d.success) return { error: JSON.stringify(d.errors).slice(0, 300) };
  const policies = d.result.map((p) => ({
    product: p.product_id,
    enabled: p.enabled,
    threshold_cents: p.threshold_cents,
    status: p.current_state?.status,
    balance_cents: p.current_state?.balance_cents ?? 0,
  }));
  const st = d.result[0]?.current_state;
  return { start: st?.billing_period_start, end: st?.billing_period_end, policies };
}

/** Ciclo por defecto (empieza el día 26) si las spend policies no responden. */
function fallbackPeriod(now = new Date()) {
  const y = now.getUTCFullYear(); const m = now.getUTCMonth();
  const start = now.getUTCDate() >= 26 ? new Date(Date.UTC(y, m, 26)) : new Date(Date.UTC(y, m - 1, 26));
  const end = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 26));
  return { start: start.toISOString(), end: end.toISOString() };
}

async function usage(env, startIso) {
  const date = startIso.slice(0, 10);
  const yesterday = new Date(Date.now() - 86400e3).toISOString().slice(0, 10);
  const query = `query($a:String!,$s:Time!,$d:Date!,$y:Date!){viewer{accounts(filter:{accountTag:$a}){
    w:workersInvocationsAdaptive(limit:10000,filter:{datetime_geq:$s}){sum{requests cpuTimeUs}}
    di:durableObjectsInvocationsAdaptiveGroups(limit:10000,filter:{date_geq:$d}){sum{requests}}
    dp:durableObjectsPeriodicGroups(limit:10000,filter:{date_geq:$d}){sum{duration}}
    r2o:r2OperationsAdaptiveGroups(limit:10000,filter:{datetime_geq:$s}){sum{requests} dimensions{actionType}}
    r2s:r2StorageAdaptiveGroups(limit:1000,filter:{date_geq:$y}){max{payloadSize metadataSize} dimensions{bucketName}}
    d1:d1AnalyticsAdaptiveGroups(limit:10000,filter:{date_geq:$d}){sum{rowsRead rowsWritten}}
    d1s:d1StorageAdaptiveGroups(limit:1000,filter:{date_geq:$y}){max{databaseSizeBytes} dimensions{databaseId}}
    kv:kvOperationsAdaptiveGroups(limit:10000,filter:{date_geq:$d}){sum{requests} dimensions{actionType}}
    q:queueMessageOperationsAdaptiveGroups(limit:10000,filter:{date_geq:$d}){sum{billableOperations}}
    c:containersUsageAdaptiveGroups(limit:10000,filter:{date_geq:$d}){sum{allocatedMemory allocatedDisk cpuTimeSec txBytes}}
  }}}`;
  const d = await cf(env, '/graphql', {
    method: 'POST',
    body: JSON.stringify({ query, variables: { a: env.ACCOUNT_ID, s: startIso, d: date, y: yesterday } }),
  });
  if (d.errors?.length) throw new Error('GraphQL: ' + JSON.stringify(d.errors).slice(0, 400));
  const a = d.data.viewer.accounts[0];
  const sum = (rows, f) => (rows || []).reduce((t, r) => t + (r.sum?.[f] || 0), 0);

  let classA = 0; let classB = 0;
  for (const r of a.r2o || []) {
    const t = r.dimensions.actionType;
    if (R2_FREE_OPS.has(t)) continue;
    if (R2_CLASS_A.has(t)) classA += r.sum.requests; else classB += r.sum.requests;
  }
  // Tamaño actual por bucket/BD (el último valor; aproximación del GB-mes).
  const lastBy = (rows, key, f) => {
    const m = new Map();
    for (const r of rows || []) m.set(r.dimensions[key], Math.max(m.get(r.dimensions[key]) || 0, f(r.max)));
    return [...m.values()].reduce((t, v) => t + v, 0);
  };
  let kvReads = 0; let kvWrites = 0;
  for (const r of a.kv || []) {
    if (r.dimensions.actionType === 'read') kvReads += r.sum.requests; else kvWrites += r.sum.requests;
  }
  return {
    workers_requests: sum(a.w, 'requests'),
    workers_cpu_ms: sum(a.w, 'cpuTimeUs') / 1000,
    do_requests: sum(a.di, 'requests'),
    do_duration_gbs: sum(a.dp, 'duration'),
    r2_storage_gb: lastBy(a.r2s, 'bucketName', (m) => m.payloadSize + m.metadataSize) / 1e9,
    r2_class_a: classA,
    r2_class_b: classB,
    d1_rows_read: sum(a.d1, 'rowsRead'),
    d1_rows_written: sum(a.d1, 'rowsWritten'),
    d1_storage_gb: lastBy(a.d1s, 'databaseId', (m) => m.databaseSizeBytes) / 1e9,
    kv_reads: kvReads,
    kv_writes: kvWrites,
    queues_ops: sum(a.q, 'billableOperations'),
    // allocatedMemory = bytes·s; allocatedDisk = bytes·s (decimal); cpuTimeSec = vCPU·s
    containers_mem_gib_h: sum(a.c, 'allocatedMemory') / 2 ** 30 / 3600,
    containers_vcpu_min: sum(a.c, 'cpuTimeSec') / 60,
    containers_disk_gb_h: sum(a.c, 'allocatedDisk') / 1e9 / 3600,
    containers_egress_gb: sum(a.c, 'txBytes') / 1e9,
  };
}

async function check(env) {
  const bill = await billing(env);
  const period = bill.start ? { start: bill.start, end: bill.end } : fallbackPeriod();
  const used = await usage(env, period.start);

  const products = Object.entries(INCLUDED).map(([k, inc]) => ({
    metric: k, used: Math.round(used[k] * 1000) / 1000, included: inc,
    pct: Math.round((used[k] / inc) * 1000) / 10, capped: CAPPED.has(k),
  })).sort((x, y) => y.pct - x.pct);

  const reasons = [];
  let level = 'ok';
  const top = products[0];
  if (top.pct >= WARN * 100) level = 'warn';
  for (const p of products) {
    if (!p.capped && p.pct >= STOP * 100) { level = 'stop'; reasons.push(`${p.metric} al ${p.pct} % de lo incluido`); }
  }
  for (const p of bill.policies || []) {
    if (p.balance_cents > 0) { level = 'stop'; reasons.push(`gasto facturable en ${p.product}: ${p.balance_cents / 100} $`); }
    if (p.status && p.status !== 'below_limit') { level = 'stop'; reasons.push(`tope de ${p.product} en estado ${p.status}`); }
    if (!p.enabled) reasons.push(`AVISO: el tope de ${p.product} está desactivado`);
  }
  if (bill.error) reasons.push(`no se pudo leer la facturación: ${bill.error}`);
  if (!bill.policies?.some((p) => p.product === 'workers' && p.enabled)) reasons.push('AVISO: no hay tope activo para Workers');

  return {
    checked_at: new Date().toISOString(),
    period,
    level,
    jobs_allowed: level !== 'stop',
    reasons,
    spend_policies: bill.policies || null,
    top: products.slice(0, 5),
    products,
  };
}

async function notify(env, prev, cur, force = false) {
  const order = { ok: 0, warn: 1, stop: 2 };
  const worse = !prev || order[cur.level] > order[prev.level];
  const alarm = cur.reasons.some((r) => r.startsWith('AVISO'));
  if (!force && !(worse && cur.level !== 'ok') && cur.level !== 'stop' && !alarm) return 'sin email';
  if (!env.RESEND_API_KEY) return 'sin RESEND_API_KEY: no se envía email';
  const rows = cur.top.map((p) => `<tr><td>${p.metric}</td><td>${p.used}</td><td>${p.included}</td><td><b>${p.pct} %</b></td></tr>`).join('');
  const html = `<p>Nivel: <b>${cur.level.toUpperCase()}</b> (trabajos de contenedor ${cur.jobs_allowed ? 'permitidos' : 'BLOQUEADOS'}).</p>
    <ul>${cur.reasons.map((r) => `<li>${r}</li>`).join('') || `<li>Uso por encima del ${WARN * 100} % en algún producto.</li>`}</ul>
    <table border="1" cellpadding="4" style="border-collapse:collapse"><tr><th>Métrica</th><th>Usado</th><th>Incluido</th><th>%</th></tr>${rows}</table>
    <p>Ciclo ${cur.period.start.slice(0, 10)} → ${cur.period.end.slice(0, 10)}. Revisa Cloudflare → Billing → Billable usage.</p>`;
  const r = await fetch('https://api.resend.com/emails', {
    method: 'POST',
    headers: { Authorization: `Bearer ${env.RESEND_API_KEY}`, 'Content-Type': 'application/json', 'User-Agent': 'godesia-guard' },
    body: JSON.stringify({ from: env.RESEND_FROM, to: [env.ALERT_EMAIL], subject: `[Cloudflare] Vigilante de gasto: ${cur.level.toUpperCase()}${force ? ' (prueba)' : ''}`, html }),
  });
  return `email ${r.status}${r.ok ? '' : ': ' + (await r.text()).slice(0, 200)}`;
}

async function runCheck(env) {
  const prev = await env.GUARD.get('status', 'json');
  let cur;
  try {
    cur = await check(env);
  } catch (e) {
    // Si no se puede medir, por prudencia no se lanzan trabajos.
    cur = { checked_at: new Date().toISOString(), level: 'stop', jobs_allowed: false,
      reasons: [`error del vigilante: ${String(e).slice(0, 300)}`], top: [], products: [], period: fallbackPeriod() };
  }
  cur.email = await notify(env, prev, cur);
  await env.GUARD.put('status', JSON.stringify(cur));
  return cur;
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(runCheck(env));
  },
  async fetch(request, env) {
    if (!env.GUARD_TOKEN || request.headers.get('x-guard-token') !== env.GUARD_TOKEN) {
      return new Response('unauthorized', { status: 401 });
    }
    const { pathname } = new URL(request.url);
    if (pathname === '/run') return Response.json(await runCheck(env));
    if (pathname === '/test-email') {
      const cur = (await env.GUARD.get('status', 'json')) || await check(env);
      return Response.json({ email: await notify(env, null, cur, true) });
    }
    if (pathname === '/token-check') {
      // Diagnóstico sin revelar el token: longitud y validez según Cloudflare.
      const t = env.CF_API_TOKEN || '';
      const v = await cf(env, `/accounts/${env.ACCOUNT_ID}/tokens/verify`);
      return Response.json({ present: !!t, length: t.length, trimmed_length: t.trim().length, verify: v.success ? v.result?.status : v.errors });
    }
    if (pathname === '/status') return Response.json((await env.GUARD.get('status', 'json')) || { level: 'unknown', jobs_allowed: false });
    return new Response('not found', { status: 404 });
  },
};
