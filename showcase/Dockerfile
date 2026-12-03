# The Showcase publisher (0284): the public build plus wrangler, opt-in by COMPOSE_PROFILES=showcase. Built from the
# repository root (`context: .`) so it has the frontend source; the final image holds no app source, only the built
# site, the Worker and wrangler.
FROM node:22-alpine AS site
WORKDIR /app
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
ARG VITE_SHOWCASE_ANALYTICS_TOKEN=
ENV VITE_SHOWCASE_ANALYTICS_TOKEN=$VITE_SHOWCASE_ANALYTICS_TOKEN \
    VITE_SHOWCASE_GO=1
# the public bundle check (frontend/scripts/public-bundle-check.mjs) runs on the very build that is published
RUN npx vite build --mode public && node scripts/public-bundle-check.mjs && cp -r dist-public /site

FROM node:22-alpine
RUN npm install -g wrangler@4.170.0 && apk add --no-cache bash jq
WORKDIR /app
COPY --from=site /site /app/site-base
# the sample data the public build carries is never published: the export's folder is the only data
RUN rm -rf /app/site-base/data
COPY showcase/worker /app/worker
COPY showcase/wrangler.toml.in showcase/publish.sh /app/
RUN chmod +x /app/publish.sh && adduser -D showcase && mkdir -p /work && chown showcase /work
USER showcase
ENTRYPOINT ["/app/publish.sh"]
