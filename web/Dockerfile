# syntax=docker/dockerfile:1.7
# DocThread web console. Stage 1 builds the static app with Node; stage 2 serves it with an unprivileged nginx
# (non-root, port 8080) that also proxies /v1, /healthz and /readyz to the API so the browser sees one origin.
#
#   docker build -t docthread-web web/
#   docker run --rm -p 8080:8080 -e DOCTHREAD_API_URL=http://host.docker.internal:8000 docthread-web
#   open http://localhost:8080/app/

FROM node:26-alpine AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine AS runtime
# Where nginx forwards API calls: the API service name in Compose or Kubernetes.
ENV DOCTHREAD_API_URL=http://api:8000 \
    NGINX_ENVSUBST_FILTER=^DOCTHREAD_ \
    NGINX_ENVSUBST_OUTPUT_DIR=/tmp
COPY nginx-main.conf /etc/nginx/nginx.conf
# The image's entrypoint renders /etc/nginx/templates/*.template into $NGINX_ENVSUBST_OUTPUT_DIR at start-up.
COPY nginx.conf /etc/nginx/templates/docthread-web.conf.template
COPY --from=build /src/dist /usr/share/nginx/html/app
EXPOSE 8080
USER 101
HEALTHCHECK --interval=30s --timeout=3s --retries=3 CMD wget -qO- http://127.0.0.1:8080/app/ >/dev/null || exit 1
