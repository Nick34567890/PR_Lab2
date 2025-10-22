FROM python:3.12-slim

WORKDIR /app

COPY server.py test_performance.py ./

COPY content ./content

EXPOSE 8010

CMD ["python", "server.py", "content"]