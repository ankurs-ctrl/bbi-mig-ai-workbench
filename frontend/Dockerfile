ARG NODE_BASE_IMAGE=public.ecr.aws/docker/library/node:22-alpine
FROM ${NODE_BASE_IMAGE} AS deps

WORKDIR /app

COPY zscaler_ca.pem /usr/local/share/ca-certificates/zscaler_ca.crt
ENV NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/zscaler_ca.crt

COPY package.json package-lock.json ./
RUN npm install -g npm@11 \
    && npm config set maxsockets 3 \
    && npm config set fetch-retries 5 \
    && npm config set fetch-retry-mintimeout 20000 \
    && npm config set fetch-retry-maxtimeout 120000 \
    && npm ci

FROM deps AS builder

ARG NEXT_PUBLIC_AGENT_STREAM_BATCHING_V1=true
ARG NEXT_PUBLIC_DURABLE_STTM_ROUTE_V1=true
ENV NEXT_PUBLIC_AGENT_STREAM_BATCHING_V1=${NEXT_PUBLIC_AGENT_STREAM_BATCHING_V1} \
    NEXT_PUBLIC_DURABLE_STTM_ROUTE_V1=${NEXT_PUBLIC_DURABLE_STTM_ROUTE_V1}

WORKDIR /app
COPY . .
RUN npm run build

FROM ${NODE_BASE_IMAGE} AS runner

WORKDIR /app
ENV NODE_ENV=production \
    PORT=3000 \
    HOSTNAME=0.0.0.0

COPY --from=builder /app/public ./public
COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static

EXPOSE 3000

CMD ["node", "server.js"]
