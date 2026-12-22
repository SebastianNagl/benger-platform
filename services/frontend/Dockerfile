# Optimized multi-stage Dockerfile for Next.js
FROM node:24-alpine AS base

# Install dependencies only when needed
FROM base AS deps
RUN apk add --no-cache libc6-compat
WORKDIR /app

# Copy package files and install dependencies
COPY package.json package-lock.json* ./
COPY .npmrc* ./

# Install all dependencies (including dev for build)
# Use cache mount for faster installs
RUN --mount=type=cache,target=/root/.npm \
    npm ci --no-audit --no-fund --prefer-offline

# Build stage
FROM base AS builder
WORKDIR /app

# Copy dependencies
COPY --from=deps /app/node_modules ./node_modules

# Copy source code
COPY . .

# Build configuration
ENV NEXT_TELEMETRY_DISABLED=1
ENV NODE_ENV=production

# Accept build arguments for public environment variables
ARG NEXT_PUBLIC_DISABLE_AUTO_LOGIN
ENV NEXT_PUBLIC_DISABLE_AUTO_LOGIN=${NEXT_PUBLIC_DISABLE_AUTO_LOGIN}
ARG NEXT_PUBLIC_BENGER_EDITION
ENV NEXT_PUBLIC_BENGER_EDITION=${NEXT_PUBLIC_BENGER_EDITION}
# Comma separated overlay list in load order (e.g. "rubric,extended,compliance");
# blank falls back to the edition flag above. See next.config.js.
ARG NEXT_PUBLIC_BENGER_EXTENSIONS
ENV NEXT_PUBLIC_BENGER_EXTENSIONS=${NEXT_PUBLIC_BENGER_EXTENSIONS}

# Copy production config if it exists, otherwise use default
RUN if [ -f "next.config.production.js" ]; then \
      mv next.config.production.js next.config.js; \
    fi

# Build the application with optimized memory usage
# Use standalone output for smaller deployment size
# Increase memory limit and optimize build
RUN NODE_OPTIONS="--max-old-space-size=4096" \
    NEXT_TELEMETRY_DISABLED=1 \
    npm run build

# Production stage
FROM base AS runner
WORKDIR /app

ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
# Set API URL for production container
ENV INTERNAL_API_URL=http://api:8000

# Install curl for health checks
RUN apk add --no-cache curl

# Runtime user: the `node` user (uid/gid 1000) that node:alpine already ships.
# uid 1000 matches the pod securityContext in infra/helm/benger; the former
# dedicated nextjs user (uid 1001) did not.

# Copy standalone output for optimized deployment
COPY --from=builder --chown=1000:1000 /app/.next/standalone ./
COPY --from=builder --chown=1000:1000 /app/.next/static ./.next/static
COPY --from=builder --chown=1000:1000 /app/public ./public
# Copies this build's static files into the frontend pods' shared volume
# (the Helm chart's frontend.staticRetention init container).
COPY --from=builder --chown=1000:1000 /app/scripts/retain-static.js ./scripts/retain-static.js

# Next.js writes its image-optimizer and fetch caches to .next/cache at
# runtime. WORKDIR created /app as root, so hand it to uid 1000 too.
RUN mkdir -p .next/cache && chown 1000:1000 /app /app/.next /app/.next/cache

# Copy entrypoint script
COPY docker-entrypoint.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# Add tini for proper signal handling (before switching user)
RUN apk add --no-cache tini

USER 1000

EXPOSE 3000

ENV PORT=3000
ENV HOSTNAME="0.0.0.0"

# Use tini as PID 1
ENTRYPOINT ["/sbin/tini", "--"]

# Start the application with our custom entrypoint
CMD ["/usr/local/bin/docker-entrypoint.sh"]

# Default healthcheck for a container started from this image without one of
# its own: /api/health answers from the Next.js server without rendering a
# page or calling the API. The compose files set theirs, Kubernetes ignores
# this one and runs the chart's probes; scripts/check_healthchecks.py keeps all
# of them on the same targets.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["curl", "-fsS", "-o", "/dev/null", "http://127.0.0.1:3000/api/health"]
