# TeraOps dev simulator: fake agents that speak the real agent protocol. Never deploy to production.
FROM python:3.12.8-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --uid 10002 --create-home sim && mkdir /data && chown sim /data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY teraops_sim.py .
USER sim
VOLUME ["/data"]
ENTRYPOINT ["python", "/app/teraops_sim.py"]
CMD ["run"]
