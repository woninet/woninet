# Contributing to woninet

Thank you for considering contributing to **woninet**!

Whether you're fixing a bug, improving the documentation, or implementing a new feature, your contributions are appreciated.

## Development Setup

### 1. Clone the repository

```bash
git clone https://github.com/woninet/woninet
cd woninet
```

### 2. Create a virtual environment

#### Linux/macOS

```bash
python3 -m venv --copies ../venv
source ../venv/bin/activate
```

#### Windows (PowerShell)

```powershell
py -m venv ..\venv
..\venv\Scripts\Activate.ps1
```

> **Linux:** `--copies` is recommended because Linux capabilities are applied directly to the Python executable.

### 3. Install woninet for development

```bash
pip install -e ".[test]"
```

This installs the project in editable mode together with the testing dependencies.

### 4. Configure ICMP permissions (Linux)

To allow raw ICMP without running as root:

```bash
sudo setcap cap_net_raw=eip ../venv/bin/python3
```

Alternatively, you may run the application with `sudo`, although this is not recommended.

### 5. Run woninet

```bash
woninet
```

## Changing the database schema

1. Edit the models in `woninet/database/tables.py`.
2. Generate the migration:

   ```bash
   python3 scripts/new_migration.py "short description"
   ```

3. **Review the generated file** in `woninet/migrations/alembic/versions/`:
   - Autogenerate cannot detect renames; it generates a drop plus an add, which loses data.
   - Adding a `NOT NULL` column, or making one `NOT NULL`, fails on existing rows unless you add a default or backfill the data.
   - Check that `downgrade()` reverses `upgrade()`.
4. Run the tests. `tests/test_migration_models.py` fails if the models and the migrations disagree.
5. Never edit a migration that has been released. Add a new one instead.

## Running Tests

Run the complete test suite before opening a Pull Request.

```bash
pytest
```

You may also execute individual test files.

```bash
pytest tests/test_api.py
```

## Code Style

Please ensure that all changes pass formatting and linting.

```bash
ruff format .
ruff check .
```

General guidelines:

- Use type annotations.
- Prefer absolute imports.
- Keep functions focused and readable.
- Document public APIs when appropriate.

## Project Structure

```text
woninet/
├── core/
├── database/
├── migrations/
├── server/
├── utilities/
└── main.py
```

## Branching Model

The project uses a lightweight Git workflow.

- **main** — stable releases
- **dev** — active development

Create feature branches from **dev**.

Pull Requests should target **dev**.

Releases are prepared using release branches and merged into **main**.

## Commit Messages

Write clear, concise commit messages that describe the changes introduced by the commit.

We recommend using the imperative mood for the subject line. If additional context is needed, include a body explaining what changed and why.

Examples:

```text
Add optional documentation URL to diagnostic issues
```

```text
Prevent server shutdown during monitor restart

Use synchronization in MonitorManager to prevent race
conditions between the watchdog and monitor restart.
```

```text
Refactor database session management
```

There is no required commit message format. Conventional Commits is welcome, but contributors are free to use another style as long as messages remain clear and descriptive.

## Pull Requests

Before submitting a Pull Request:

- Ensure all tests pass.
- Run Ruff formatting and linting.
- Keep Pull Requests focused on a single logical change.
- Link related GitHub issues when applicable.

---

Thank you for helping improve **woninet**.
