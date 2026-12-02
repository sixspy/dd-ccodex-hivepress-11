FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV HIVEPRESS_DB=/data/hivepress.db
RUN mkdir -p /data
EXPOSE 13040
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "13040"]
