# 0001. Hexagonal architecture: ports are `Protocol`s

- Status: Accepted
- Date: 2026-12-14

## Context

The service talks to GitHub, to Postgres, to the file system, and later to an embedding model and a search engine. We want to change these without changing the rules of the service, and we want to test the rules without a database or a network. We expect to replace some of them: the search backend is the clearest case.

## Decision

We use a hexagonal architecture (ports and adapters).

- **Domain** (`src/indexer/domain/`): plain frozen dataclasses and pure functions. No I/O and no framework imports. Examples: `Delivery`, `PullRequestSnapshot`, `parse_pull_request_event`.
- **Ports** (`src/indexer/ports/`): the things that the service needs from outside, written as `typing.Protocol` classes. Examples: `DeliveryStore`, `PullRequestProjection`. A Protocol matches by its shape, so an adapter does not inherit from it. The docstring of a port says the rules that every adapter must follow (for example, "apply the same events again, in any order, and give the same result").
- **Adapters** (`src/indexer/adapters/`): the code that implements a port with a real technology. The name is `{Port}{Technology}Adapter`, for example `DeliveryStorePostgresAdapter`. Inbound adapters (the HTTP endpoint) turn a request into a call. Outbound adapters (Postgres, files) are called by the service.
- **Services** (`src/indexer/services/`): use cases that use the ports, for example `DeliveryProjector`.
- **Composition root:** `create_app` in `app.py` is the only place that picks an adapter for a port. Everything else gets its ports as arguments.
- **Tests:** each port has a fake in `tests/fakes.py`. A contract test runs the same cases against the fake and against the real adapter, so the fake stays honest.

## Consequences

- We can test a rule with the fakes, fast and without Postgres. The Postgres adapters have their own tests, which need the compose database.
- A port is a promise. We write the rules in its docstring, and we test them in the contract test. A rule that is only in the head of the author gets lost.
- There is more code than in a simple design: a port, an adapter and a fake for each thing. We accept this cost where we expect a second implementation or where the fake saves test time. We do not make a port for something that has one use and no I/O.
- Nothing yet stops the domain from importing a framework. A check with a tool such as import-linter could do this. Until then, review must catch it.

## Alternatives

- **Abstract base classes for the ports.** They force adapters to inherit and import the port. A `Protocol` keeps the adapters free of the port module.
- **A simple layered design with the database calls in the services.** It is less code at the start. It makes the tests need Postgres, and it makes a change of search engine touch the rules.

## Revisit when

The number of ports grows faster than the number of real adapters, or the fakes cost more to keep than they save.
