FROM node:22-bookworm-slim AS node

FROM python:3.12-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    NODE_ENV=production \
    PATH="/usr/local/bin:${PATH}"

# Official Node 22 binaries. Copy only Node/npm so the Python 3.12 install in
# /usr/local stays intact.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && node --version \
    && npm --version

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && python -c "import httpx, mcp; print('installed', 'httpx', httpx.__version__, 'mcp', mcp.__file__)"

COPY package.json package-lock.json ./
RUN npm ci --omit=dev \
    && node -e "const fs=require('fs'); if(!fs.existsSync('node_modules/cbb-mcp-server/dist/index.js')) process.exit(1); console.log('installed cbb-mcp-server')"

COPY . .

RUN mkdir -p /app/cache

EXPOSE 8000

CMD ["python", "server.py"]
