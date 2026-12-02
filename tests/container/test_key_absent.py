"""The Privatemode key is nowhere but the sidecar's secret file (quickstart V5, SC-004, FR-009)."""

from tests.container.conftest import DUMMY_KEY, IMAGE, stream_holds


def test_key_appears_nowhere_outside_the_secret_file(deployment):
    deployment.up(COMPOSE_PROFILES="privatemode", PII_PROXY_CONFIDENTIAL_ENABLED="true")
    needle = DUMMY_KEY.encode()
    places = {}
    for service in ("main", "privatemode"):
        container = deployment.inspect(service)
        places[f"docker inspect {service}"] = str(container)
        env = deployment.compose("exec", "-T", service, "env").stdout
        places[f"{service} environment"] = env
        places[f"{service} logs"] = deployment.logs(service)
    places["docker compose config"] = deployment.compose("config").stdout
    for name, text in places.items():
        assert DUMMY_KEY not in text, name

    main = deployment.inspect("main")["Id"]
    assert not stream_holds(["docker", "export", main], needle), "docker export main"
    assert not stream_holds(["docker", "save", IMAGE], needle), "docker save"
