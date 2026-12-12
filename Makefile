.PHONY: install up down migrate serve web test lint fmt bench

install:
	uv sync

up:
	docker compose up -d --wait

down:
	docker compose down

migrate:
	uv run atlas db migrate

serve:
	uv run atlas serve

# builds the UI into web/dist, where `atlas serve` picks it up. for a site
# that puts Atlas under a path: make web BASE=/atlas/. SITE is the page's full
# address, for link previews: SITE=https://example.com/atlas/
web:
	cd web && npm ci && ATLAS_BASE=$(BASE) ATLAS_SITE_URL=$(SITE) npm run build

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .

# needs django 5.1 indexed first, see docs/evaluation.md
bench:
	uv run atlas eval check benchmarks/django-5.1
	uv run atlas eval run benchmarks/django-5.1
