/**
 * godesia-ingest — receptor TEMPORAL de la migración Railway → Cloudflare (Fase 1).
 *
 * Railway (backend/r2_export.py) recorre su volumen data/photos/ y:
 *   POST /missing  {items:[{key,size}]}  → {missing:[key...]}  (los que R2 no tiene o con otro tamaño)
 *   PUT  /o/<key codificada>  (cuerpo = fichero) → lo guarda en el bucket godesia-photos
 * Todo exige la cabecera x-ingest-token = secreto INGEST_TOKEN.
 * Nunca acepta bases de datos ni nada de _auth/ o _db/ (defensa en profundidad:
 * el exportador ya los excluye). Se borra tras el corte.
 */

const FORBIDDEN = [/^_auth\//, /^_db\//, /\.db$/, /-wal$/, /-shm$/, /\.jsonl$/, /^_contrib\/(?!palaz_thumbs\/)/];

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

    return new Response('not found', { status: 404 });
  },
};
