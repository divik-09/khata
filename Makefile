.PHONY: db run test load load-hot chaos

db:        ## Postgres in Docker, plus the test database
	docker compose up -d db
	sleep 3; docker compose exec db createdb -U khata khata_test 2>/dev/null || true

run:       ## API on :8000 with 4 worker processes (interactive docs at /docs)
	uvicorn app.api:app --port 8000 --workers 4

test:      ## 28 tests against real Postgres
	python -m pytest

load:      ## load test, payments spread across accounts (start `make run` first)
	python -m scripts.loadtest --seconds 20 --concurrency 32 --scenario spread

load-hot:  ## load test, everyone pays one merchant
	python -m scripts.loadtest --seconds 20 --concurrency 32 --scenario hot

chaos:     ## kill the server and cut database sessions under load, then verify exactly-once
	python -m scripts.chaos --kills 8 --clients 8
