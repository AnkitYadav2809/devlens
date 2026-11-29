# DevLens web: the built React app served by Caddy, which also proxies /api and /mcp to the
# backend and gets HTTPS certificates by itself when SITE_ADDRESS is a domain name.
FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM caddy:2-alpine
COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/dist /srv
EXPOSE 80 443
