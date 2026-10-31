from pathlib import Path

import yaml


def _compose_services() -> dict:
    compose_path = Path(__file__).resolve().parents[4] / "docker" / "docker-compose.yaml"
    return yaml.safe_load(compose_path.read_text(encoding="utf-8"))["services"]


def test_docker_compose_should_not_interpolate_postgres_credentials_into_sqlalchemy_uri():
    compose_path = Path(__file__).resolve().parents[4] / "docker" / "docker-compose.yaml"
    compose_text = compose_path.read_text(encoding="utf-8")

    assert "SQLALCHEMY_DATABASE_URI: postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@llmops-db:5432/${POSTGRES_DB}?client_encoding=utf8" not in compose_text
    assert "SQLALCHEMY_DATABASE_URI:" not in compose_text


def test_docker_compose_should_keep_api_env_file_as_single_source_of_truth():
    compose_path = Path(__file__).resolve().parents[4] / "docker" / "docker-compose.yaml"
    compose_text = compose_path.read_text(encoding="utf-8")

    assert "env_file:" in compose_text
    assert "../api/.env" in compose_text


def test_docker_compose_should_not_require_ui_build_env_file():
    compose_path = Path(__file__).resolve().parents[4] / "docker" / "docker-compose.yaml"
    compose_text = compose_path.read_text(encoding="utf-8")

    assert ".ui-build.env" not in compose_text
    assert "context: .." in compose_text
    assert "dockerfile: ui/Dockerfile" in compose_text


def test_ui_dockerfile_should_read_vite_api_prefix_from_api_env():
    dockerfile_path = Path(__file__).resolve().parents[4] / "ui" / "Dockerfile"
    dockerfile_text = dockerfile_path.read_text(encoding="utf-8")

    assert "COPY api/.env* /app/api/" in dockerfile_text
    assert "read-dotenv-value.mjs /app/api/.env VITE_API_PREFIX" in dockerfile_text


def test_api_env_example_should_document_vite_api_prefix():
    env_example_path = Path(__file__).resolve().parents[4] / "api" / ".env.example"
    env_example_text = env_example_path.read_text(encoding="utf-8")

    assert "VITE_API_PREFIX=" in env_example_text


def test_chat_execution_workers_should_share_browser_and_computer_worker_env():
    """对话任务化后在 Celery 执行，桌面端相关 worker 变量不能只配在 llmops-api。

    历史故障（2026-10-31）：任务在 llmops-celery 中运行，容器缺少
    BROWSER_AUTOMATION_*，browser_action 误报「未配置/无在线设备」，而 API
    进程看起来一切正常。
    """
    services = _compose_services()
    required = {
        "BROWSER_AUTOMATION_URL",
        "BROWSER_AUTOMATION_TOKEN",
        "COMPUTER_CONTROL_URL",
        "COMPUTER_CONTROL_TOKEN",
    }
    for service_name in ("llmops-api", "llmops-celery", "llmops-celery-beat"):
        environment = services[service_name].get("environment") or {}
        missing = required - set(environment)
        assert not missing, f"{service_name} 缺少环境变量: {sorted(missing)}"
