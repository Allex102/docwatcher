.PHONY: build up stop down

build:
	docker compose build

up:
	docker compose up --no-build --wait

stop:
	docker compose stop

down:
	docker compose down
