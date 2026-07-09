FROM python:3.11-slim

WORKDIR /app

COPY integration/physics_v2/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# The new sim core
COPY sim /app/sim
# The integration adapter
COPY integration /app/integration

ENV PYTHONPATH=/app
CMD ["python", "-m", "integration.physics_v2.main"]
