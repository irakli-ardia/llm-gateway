.PHONY: install dev start docker-start lint typecheck test check price-sync loadtest

BIOME = frontend/node_modules/.bin/biome

install:
	cd backend && uv sync --locked
	cd frontend && npm ci --ignore-scripts

# Backend on :8000 with reload, Vite on :5173; Ctrl-C stops both.
dev:
	(cd backend && exec uv run uvicorn --factory app.main:create_app --reload) & pid=$$!; \
	trap 'kill $$pid' EXIT; cd frontend && npm run dev

start:
	cd frontend && npm run build
	cd backend && uv run python -m app.seed
	cd backend && uv run uvicorn --factory app.main:create_app

# Secrets print once from the throwaway seed container, then the server starts.
docker-start:
	mkdir -p backend/data
	touch .env && chmod 600 .env
	export HOST_UID=$$(id -u) HOST_GID=$$(id -g); \
	docker compose run --rm gateway python -m app.seed && docker compose up

lint:
	cd backend && uv run ruff check . && uv run ruff format --check .
	$(BIOME) check frontend scripts

typecheck:
	cd backend && uv run mypy
	cd frontend && npm run typecheck

test:
	cd backend && uv run pytest
	cd frontend && npm test

# Previews upstream price changes; APPLY=1 writes them to backend/catalog.json.
price-sync:
	cd backend && uv run python -m app.pricing.sync $(if $(APPLY),--apply)

# Self-contained: builds its own mock-upstream gateway on 127.0.0.1 with a temporary database.
loadtest:
	cd backend && PYTHONPATH=. uv run --frozen --offline python ../scripts/loadtest.py --requests $(or $(N),200) --concurrency $(or $(C),10)

check: lint typecheck test
	cd frontend && npm run build
