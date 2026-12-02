FROM docker.io/library/node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY index.html tsconfig.json vite.config.js ./
COPY src ./src
COPY public ./public
RUN npm run build

FROM docker.io/nginxinc/nginx-unprivileged:stable-alpine
COPY --chmod=0644 nginx.conf /etc/nginx/conf.d/default.conf
COPY --chmod=0644 nginx.demo.conf /etc/nginx/stress-api.conf
COPY --from=build /app/dist/ /usr/share/nginx/html/
EXPOSE 8080
