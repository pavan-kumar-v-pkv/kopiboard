FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "fastapi>=0.110" "uvicorn[standard]>=0.29"
COPY relay/ /app/relay/
RUN useradd -m relay && chown -R relay /app
USER relay
EXPOSE 8787
CMD ["python", "-m", "relay.server", "--host", "0.0.0.0", "--port", "8787"]
