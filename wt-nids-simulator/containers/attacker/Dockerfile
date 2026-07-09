FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    iproute2 net-tools procps \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY containers/attacker/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY src /app/src

CMD ["python", "-m", "src.attacker.main"]
