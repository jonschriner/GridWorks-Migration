import Fastify, { type FastifyInstance } from 'fastify';
import type { AppContext } from './context.js';
import { HttpError } from './errors.js';
import { collabRoutes } from './routes/collab.js';
import { metaRoutes } from './routes/meta.js';
import { shareRoutes } from './routes/shares.js';
import { sheetRoutes } from './routes/sheets.js';
import { updateRequestRoutes } from './routes/updateRequests.js';
import { workspaceRoutes } from './routes/workspaces.js';
import { staticHandler } from './static.js';

const PUBLIC_PREFIXES = ['/api/health', '/api/config', '/api/public/', '/api/dev/users'];

export interface BuildOptions {
  logger?: boolean | { level: string };
}

export async function buildApp(ctx: AppContext, opts: BuildOptions = {}): Promise<FastifyInstance> {
  const app = Fastify({ logger: opts.logger ?? false, bodyLimit: 2 * 1024 * 1024, trustProxy: true, maxParamLength: 500 });

  app.decorateRequest('user', null);

  // Attachments are uploaded as raw bytes.
  app.addContentTypeParser('application/octet-stream', { parseAs: 'buffer', bodyLimit: ctx.cfg.maxUploadBytes }, (_req, payload, done) => {
    done(null, payload);
  });

  app.addHook('onRequest', async (req) => {
    const path = (req.url ?? '').split('?')[0];
    if (!path.startsWith('/api/')) return;
    if (PUBLIC_PREFIXES.some((p) => path === p || path.startsWith(p))) return;
    req.user = await ctx.auth.authenticate(req.headers);
  });

  app.addHook('onSend', async (_req, reply, payload) => {
    reply.header('x-frame-options', 'DENY');
    reply.header('referrer-policy', 'no-referrer');
    return payload;
  });

  app.setErrorHandler((err, req, reply) => {
    if (err instanceof HttpError) {
      return reply.code(err.statusCode).send({ error: err.message, code: err.code });
    }
    const status = (err as { statusCode?: number }).statusCode;
    if (status && status >= 400 && status < 500) {
      return reply.code(status).send({ error: (err as Error).message, code: (err as { code?: string }).code });
    }
    req.log.error({ err }, 'unhandled error');
    return reply.code(500).send({ error: 'Internal server error' });
  });

  metaRoutes(app, ctx);
  workspaceRoutes(app, ctx);
  sheetRoutes(app, ctx);
  shareRoutes(app, ctx);
  collabRoutes(app, ctx);
  updateRequestRoutes(app, ctx);

  app.setNotFoundHandler(staticHandler(ctx.cfg.webDistDir));
  return app;
}
