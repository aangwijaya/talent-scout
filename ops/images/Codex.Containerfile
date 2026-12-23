ARG CLIENT
FROM ${CLIENT}
RUN npm install -g @openai/codex@0.180.0 && codex --version && npm cache clean --force
