.PHONY: install dev start lint typecheck test check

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

lint:
	cd backend && uv run ruff check . && uv run ruff format --check .
	$(BIOME) check frontend scripts

typecheck:
	cd backend && uv run mypy
	cd frontend && npm run typecheck

test:
	cd backend && uv run pytest
	cd frontend && npm test

check: lint typecheck test
	cd frontend && npm run build
