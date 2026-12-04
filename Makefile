IMAGE ?= ghcr.io/your-org/tally
TAG   ?= dev

.PHONY: dev test lint image run helm-template

dev:            ## install for local development
	pip install -e ".[postgres,dev]"

test:           ## run tests (set TALLY_TEST_POSTGRES_URL to include Postgres)
	pytest -q

lint:
	ruff check src tests

image:
	docker build -t $(IMAGE):$(TAG) .

run:            ## run locally against Slack using ./.env
	set -a; . ./.env; set +a; TALLY_DATABASE_URL=sqlite://./data/tally.db python -m tally

helm-template:
	helm template tally deploy/helm/tally --set slack.botToken=xoxb-x --set slack.appToken=xapp-x
