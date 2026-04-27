.PHONY: help init test lint sync clean

help: ## Show this help message
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

init: ## Install dependencies into .venv via uv
	uv sync --all-extras

test: init ## Run tests with coverage report
	uv run pytest --cov=. --cov-report=term-missing tests/

lint: init ## Run ruff linter and formatter check
	uv run ruff check .
	uv run ruff format --check .

sync: init ## Run Mermaid Chart sync
	uv run python sync.py

clean: ## Remove virtual environment and caches
	rm -rf .venv __pycache__ .pytest_cache .coverage
