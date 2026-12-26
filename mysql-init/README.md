# MySQL initialization

Neither [development Compose](../docker-compose.yml) nor [load-test Compose](../docker-compose.loadtest.yml) mounts this directory. SQL files placed here do not run automatically.

Alembic manages the schema. For a fresh development database, start the stack and run `docker compose run --rm backend alembic upgrade head` from the repository root. The load-test backend runs the migration on startup.

For an existing database, review the [migration instructions](../docs/design-host-admin.md#4-database-and-migration) first. To add sample data after startup, follow [Load the demo quiz](../docs/quiz-guide.md#load-the-demo-quiz).
