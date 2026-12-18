# TeraOps web: build the PWA, serve it with nginx.
FROM node:24.14.0-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run test && npm run build

FROM nginx:1.28.0-alpine
RUN rm /etc/nginx/conf.d/default.conf
# Rendered by the image's entrypoint (envsubst of defined variables only) into conf.d/.
COPY nginx.conf /etc/nginx/templates/teraops.conf.template
ENV TUNNEL_IP=127.0.0.2
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
  CMD wget -qO- http://127.0.0.1:8080/web-health || exit 1
