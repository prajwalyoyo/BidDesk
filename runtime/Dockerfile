FROM python:3.12-slim
WORKDIR /app
COPY runtime/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY layer/python/domain.py runtime/*.py ./
ENV PYTHONUNBUFFERED=1
USER 1000
CMD ["python","main.py"]
