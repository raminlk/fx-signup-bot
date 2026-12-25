FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# chromium + system deps for Playwright
RUN playwright install --with-deps chromium

COPY . .

CMD ["python", "fx_telegram_bot.py"]
