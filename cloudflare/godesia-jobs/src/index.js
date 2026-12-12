/**
 * godesia-jobs — contenedor de trabajos de Godesia (Fase 4 de la migración a Cloudflare).
 *
 * El contenedor ejecuta el MISMO backend que Railway (FastAPI + hilos + subprocesos) para
 * lo que no cabe en el Worker Python: importar godes.ged, Palazuelos (Cabina, Crecer el
 * árbol, Comparador, comparar fotos), duplicados, ficheros de fotos, PDF de cementerios…
 * Sus datos son los mismos (D1 + R2) a través de la API interna /__api/* de este Worker.
 *
 * Todas las peticiones llevan la cabecera x-jobs-token (secreto JOBS_TOKEN):
 *   - el Worker `godesia` reenvía aquí las rutas de admin pesadas (service binding JOBS);
 *   - el contenedor usa /__api/d1/*, /__api/r2/*, /__api/r2list/* para leer y escribir datos.
 *
 * Gasto (Containers no tiene tope duro de Cloudflare): una sola instancia `basic`
 * (1 GiB), se duerme a los 5 min sin peticiones salvo que esté trabajando (máx. 3 h por
 * encendido); cada encendido se apunta en D1 cost_ledger y NO se arranca si el ciclo de
 * facturación (26→25) pasaría del 70 % de las 25 GiB-h incluidas, o si godesia-guard
 * dice que no (KV status.jobs_allowed).
 */
import { Container, getContainer } from '@cloudflare/containers';

const MEM_GIB = 1;               // instance_type basic
const INCLUDED_GIB_H = 25;       // incluido en Workers Paid
const BUDGET_SHARE = 0.7;
const MAX_BUSY_MS = 3 * 3600 * 1000;

export class GodesiaJobs extends Container {
  defaultPort = 8080;
  sleepAfter = '5m';

  constructor(ctx, env) {
    super(ctx, env);
    this.envVars = { JOBS_API_URL: env.API_URL, JOBS_TOKEN: env.JOBS_TOKEN };
  }

  async onStart() {
    await this.ctx.storage.put('startedAt', Date.now());
  }

  async onStop() {
    const started = await this.ctx.storage.get('startedAt');
    if (!started) return;
    const seconds = (Date.now() - started) / 1000;
    await this.env.DB.prepare('INSERT INTO cost_ledger (started_at, seconds, gib) VALUES (?, ?, ?)')
      .bind(new Date(started).toISOString(), seconds, MEM_GIB).run();
    await this.ctx.storage.delete('startedAt');
  }

  // Al cumplirse sleepAfter: si hay un trabajo en marcha (importación, comparación…)
  // se le da más tiempo, hasta MAX_BUSY_MS; si no, se apaga (el contenedor sube lo
  // pendiente al recibir SIGTERM).
  async onActivityExpired() {
    try {
      const r = await this.containerFetch('http://container/__busy');
      const b = await r.json();
      if (b.busy && Date.now() - b.since * 1000 < MAX_BUSY_MS) {
        this.renewActivityTimeout();
        return;
      }
    } catch (e) {
      console.log('busy-check falló:', String(e));
    }
    await this.stop();
  }
}

function cycleStart(now = new Date()) {
  // Ciclo de facturación de la cuenta: del día 26 al 25.
  const y = now.getUTCFullYear(), m = now.getUTCMonth();
  const start = now.getUTCDate() >= 26 ? Date.UTC(y, m, 26) : Date.UTC(y, m - 1, 26);
  return new Date(start).toISOString();
}

async function usedGibHours(env) {
  const r = await env.DB.prepare('SELECT COALESCE(SUM(seconds * gib), 0) AS s FROM cost_ledger WHERE started_at >= ?')
    .bind(cycleStart()).first();
  // El encendido en curso se apunta al apagarse (onStop); como mucho son 3 h de más.
  return { gibH: (r ? r.s : 0) / 3600 };
}

async function gate(env) {
  const status = await env.GUARD.get('status', 'json');
  if (status && status.jobs_allowed === false) {
    return `godesia-guard ha parado los trabajos: ${(status.reasons || []).join('; ')}`;
  }
  const { gibH } = await usedGibHours(env);
  const limit = INCLUDED_GIB_H * BUDGET_SHARE;
  if (gibH >= limit) {
    return `Presupuesto de contenedor del ciclo agotado (${gibH.toFixed(1)} de ${limit} GiB-h). ` +
      `Vuelve a estar disponible el día 26.`;
  }
  return null;
}

function bucket(env, name) {
  if (name === 'PHOTOS') return env.PHOTOS;
  if (name === 'DATA') return env.DATA;
  return null;
}

async function api(request, env, url) {
  const p = url.pathname;
  if (request.method === 'POST' && p === '/__api/d1/all') {
    const { sql, params } = await request.json();
    const r = await env.DB.prepare(sql).bind(...(params || [])).all();
    return Response.json({ results: r.results });
  }
  if (request.method === 'POST' && p === '/__api/d1/batch') {
    const { statements } = await request.json();
    if (!Array.isArray(statements) || statements.length > 900) {
      return new Response('máx. 900 sentencias por lote', { status: 400 });
    }
    try {
      await env.DB.batch(statements.map((s) => env.DB.prepare(s.sql).bind(...(s.params || []))));
    } catch (e) {
      return new Response(String(e && e.message || e), { status: 500 });
    }
    return Response.json({ ok: true });
  }
  if (p === '/__api/usage') {
    const { gibH } = await usedGibHours(env);
    return Response.json({ cycle_start: cycleStart(), gib_hours: gibH,
      limit_gib_hours: INCLUDED_GIB_H * BUDGET_SHARE, included_gib_hours: INCLUDED_GIB_H });
  }
  let m = p.match(/^\/__api\/r2list\/(PHOTOS|DATA)$/);
  if (m && request.method === 'GET') {
    const opts = {};
    for (const k of ['prefix', 'cursor', 'delimiter']) {
      const v = url.searchParams.get(k);
      if (v) opts[k] = v;
    }
    const res = await bucket(env, m[1]).list(opts);
    return Response.json({ objects: res.objects.map((o) => ({ key: o.key, size: o.size })),
      truncated: res.truncated, cursor: res.truncated ? res.cursor : null });
  }
  m = p.match(/^\/__api\/r2\/(PHOTOS|DATA)\/(.+)$/);
  if (m) {
    const b = bucket(env, m[1]);
    const key = decodeURIComponent(m[2]);
    if (request.method === 'GET') {
      const obj = await b.get(key);
      return obj ? new Response(obj.body, { headers: { 'content-length': String(obj.size) } })
        : new Response('not found', { status: 404 });
    }
    if (request.method === 'HEAD') {
      const obj = await b.head(key);
      return new Response(null, { status: obj ? 200 : 404 });
    }
    if (request.method === 'PUT') {
      const obj = await b.put(key, request.body);
      return Response.json({ key, size: obj.size });
    }
    if (request.method === 'DELETE') {
      await b.delete(key);
      return Response.json({ ok: true });
    }
  }
  return new Response('not found', { status: 404 });
}

export default {
  async fetch(request, env) {
    const token = request.headers.get('x-jobs-token');
    if (!env.JOBS_TOKEN || token !== env.JOBS_TOKEN) {
      return new Response('forbidden', { status: 403 });
    }
    const url = new URL(request.url);
    if (url.pathname.startsWith('/__api/')) {
      return api(request, env, url);
    }
    // Ruta de admin reenviada por el Worker godesia → contenedor (con presupuesto).
    const refused = await gate(env);
    if (refused) {
      return Response.json({ detail: refused, error: 'jobs_budget' }, { status: 503 });
    }
    const headers = new Headers(request.headers);
    headers.delete('x-jobs-token');
    return getContainer(env.JOBS).fetch(new Request(request, { headers }));
  },
};
