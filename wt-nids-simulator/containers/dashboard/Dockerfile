FROM python:3.11-slim

WORKDIR /app

COPY containers/dashboard/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY src /app/src

EXPOSE 8080

CMD ["python", "-m", "src.dashboard.main"]
