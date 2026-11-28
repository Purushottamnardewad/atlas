.PHONY: install up down migrate test lint fmt

install:
	uv sync

up:
	docker compose up -d --wait

down:
	docker compose down

migrate:
	uv run atlas db migrate

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .
