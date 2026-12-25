FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static
COPY reports ./reports

# Train the four machine models at build time: the container then starts in about a second.
RUN python -c "from pathlib import Path; from app.assets import ASSETS; from app.detection import load_or_fit; [load_or_fit(a, Path('models')) for a in ASSETS]"

RUN useradd --create-home --uid 1000 assistant && chown -R assistant /srv
USER assistant

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
