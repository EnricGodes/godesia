/**
 * godesia-ingest — receptor TEMPORAL de la migración Railway → Cloudflare (Fase 1).
 *
 * Railway (backend/r2_export.py) recorre su volumen data/photos/ y:
 *   POST /missing  {items:[{key,size}]}  → {missing:[key...]}  (los que R2 no tiene o con otro tamaño)
 *   PUT  /o/<key codificada>  (cuerpo = fichero) → lo guarda en el bucket godesia-photos
 *   POST /d1/exec   {statements:[{sql,params}]} → ejecuta en lote en la D1 godesia-data (Fase 2)
 *   GET  /d1/digest?table=X → filas y sha256 de la tabla (misma normalización que backend/d1_export.py)
 *   PUT  /snapshot/<nombre>.db → instantánea de godesia.db en el bucket godesia-data (Fase 3)
 * Todo exige la cabecera x-ingest-token = secreto INGEST_TOKEN.
 * Nunca acepta bases de datos ni nada de _auth/ o _db/ (defensa en profundidad:
 * el exportador ya los excluye). Se borra tras el corte.
 */

const FORBIDDEN = [/^_auth\//, /^_db\//, /\.db$/, /-wal$/, /-shm$/,
  /^_contrib\/(?!palaz_thumbs\/|suggestions\/|unresolved_queries\.jsonl$)/];

function allowed(key) {
  return typeof key === 'string' && key.length > 0 && key.length < 1024
    && !key.startsWith('/') && !key.includes('..') && !FORBIDDEN.some((re) => re.test(key));
}

export default {
  async fetch(request, env) {
    if (!env.INGEST_TOKEN || request.headers.get('x-ingest-token') !== env.INGEST_TOKEN) {
      return new Response('unauthorized', { status: 401 });
    }
    const url = new URL(request.url);

    if (request.method === 'POST' && url.pathname === '/missing') {
      const { items } = await request.json();
      if (!Array.isArray(items) || items.length > 500) return new Response('máx. 500 por lote', { status: 400 });
      const missing = [];
      const rejected = [];
      await Promise.all(items.map(async ({ key, size }) => {
        if (!allowed(key)) { rejected.push(key); return; }
        const head = await env.PHOTOS.head(key);
        if (!head || head.size !== size) missing.push(key);
      }));
      return Response.json({ missing, rejected });
    }

    if (request.method === 'PUT' && url.pathname.startsWith('/o/')) {
      const key = decodeURIComponent(url.pathname.slice(3));
      if (!allowed(key)) return new Response('clave no permitida', { status: 403 });
      const obj = await env.PHOTOS.put(key, request.body, {
        httpMetadata: { contentType: request.headers.get('content-type') || 'application/octet-stream' },
      });
      return Response.json({ key, size: obj.size });
    }

    if (request.method === 'PUT' && url.pathname.startsWith('/snapshot/')) {
      const name = url.pathname.slice('/snapshot/'.length);
      if (!/^godesia-[0-9TZ-]+\.db$/.test(name)) return new Response('nombre no válido', { status: 400 });
      const obj = await env.DATA.put(`snapshots/${name}`, request.body);
      return Response.json({ key: `snapshots/${name}`, size: obj.size });
    }

    if (request.method === 'POST' && url.pathname === '/d1/exec') {
      const { statements } = await request.json();
      if (!Array.isArray(statements) || statements.length > 200) return new Response('máx. 200 por lote', { status: 400 });
      await env.DB.batch(statements.map((s) => env.DB.prepare(s.sql).bind(...(s.params || []))));
      return Response.json({ ok: true, n: statements.length });
    }

    if (request.method === 'GET' && url.pathname === '/d1/digest') {
      const table = url.searchParams.get('table') || '';
      if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(table)) return new Response('tabla no válida', { status: 400 });
      const rows = await env.DB.prepare(`SELECT * FROM "${table}" ORDER BY rowid`).raw();
      const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(rows)));
      const sha256 = [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');
      return Response.json({ table, rows: rows.length, sha256 });
    }

    return new Response('not found', { status: 404 });
  },
};
