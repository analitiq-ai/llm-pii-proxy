"""Detector switches (quickstart V2 without the sidecar; US1 scenarios 2-4, FR-004)."""

import httpx

from tests.container.conftest import EMAIL, KEY, SESSION, refusal, scrubbed, v1_body


def send_v1(deployment) -> tuple[dict[str, int], str]:
    """The V1 request's scrub counts, and the content the stub received."""
    r = httpx.post(f"{deployment.proxy}/v1/messages", json=v1_body(), headers=SESSION, timeout=60)
    assert r.status_code == 200
    [forwarded] = deployment.recorded()
    return scrubbed(r.headers["x-pii-proxy-scrubbed"]), forwarded["messages"][0]["content"]


def test_personal_data_detection_off(deployment):
    deployment.up(PII_PROXY_PII_DETECTION_ENABLED="false")
    components = deployment.report()["components"]
    assert components["pii_detection"] == {"on": False}
    assert components["secret_detection"] == {"on": True, "ok": True}

    counts, content = send_v1(deployment)
    assert counts == {"SECRET": 1}
    assert KEY not in content and EMAIL in content


def test_secret_detection_off(deployment):
    deployment.up(PII_PROXY_SECRET_DETECTION_ENABLED="false")
    components = deployment.report()["components"]
    assert components["pii_detection"] == {"on": True, "ok": True}
    assert components["secret_detection"] == {"on": False}

    counts, content = send_v1(deployment)
    assert counts.keys() == {"EMAIL", "PHONE"}
    assert EMAIL not in content and KEY in content


def test_no_component_on_refuses(deployment):
    msg = refusal(
        deployment.run_main(
            PII_PROXY_PII_DETECTION_ENABLED="false", PII_PROXY_SECRET_DETECTION_ENABLED="false"
        )
    )
    assert msg.startswith("no component is on")
    for name in (
        "PII_PROXY_PII_DETECTION_ENABLED",
        "PII_PROXY_SECRET_DETECTION_ENABLED",
        "PII_PROXY_SHIM_ENABLED",
    ):
        assert name in msg


def test_tracing_without_a_detector_refuses(deployment):
    msg = refusal(
        deployment.run_main(
            PII_PROXY_PII_DETECTION_ENABLED="false",
            PII_PROXY_SECRET_DETECTION_ENABLED="false",
            PII_PROXY_TRACE_LEGS="upstream_out",
        )
    )
    for name in (
        "PII_PROXY_TRACE_LEGS",
        "PII_PROXY_PII_DETECTION_ENABLED",
        "PII_PROXY_SECRET_DETECTION_ENABLED",
    ):
        assert name in msg
