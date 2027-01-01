"""Review Jan 1, 2027 (P10): the evidence fixture and the Compose smoke test refuse the wrong target
before writing anything, and the smoke test only ever tears down its own Compose project.

The smoke-script tests run deploy/compose-smoke.sh from a throwaway copy with a fake `docker`
that records every call, so no container is started and the real checkout is never touched.
"""
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from extensions import db
from models import AppUser, PayPeriod

REPO = Path(__file__).resolve().parents[2]


# ── Evidence fixture ─────────────────────────────────────────────────────────────────────────
def _expect(name, specific):
    """The database-name guard runs first. On a database whose name carries no disposable marker
    (a developer's local full-suite database, say) that earlier refusal is the one expected."""
    if any(m in (name or "").lower() for m in ("demo", "test", "smoke")):
        return specific
    return "no disposable marker"


def _periods_snapshot():
    return sorted((p.period_id, p.status) for p in PayPeriod.query.all())


@pytest.mark.parametrize("env, why", [
    ({}, "not set"),
    ({"PROSHIFTS_DISPOSABLE_DB": "some_other_db"}, "does not match"),
], ids=["no_marker", "wrong_database"])
def test_p10_fixture_refuses_without_the_disposable_marker(app, world, env, why):
    from scripts import demo_evidence
    import models
    with app.app_context():
        before = _periods_snapshot()
        with pytest.raises(demo_evidence.Refused, match=why):
            demo_evidence.check_target(db, models, env)
        assert _periods_snapshot() == before


def test_p10_fixture_refuses_a_database_with_a_real_looking_email(app, world):
    from scripts import demo_evidence
    import models
    with app.app_context():
        name = db.engine.url.database
        u = AppUser.query.first()
        u.user_email = "someone@gmail.com"
        db.session.commit()
        with pytest.raises(demo_evidence.Refused, match=_expect(name, "non-reserved email")):
            demo_evidence.check_target(db, models, {"PROSHIFTS_DISPOSABLE_DB": name})


def test_p10_fixture_refuses_without_the_demo_company(app, world):
    from scripts import demo_evidence
    import models
    with app.app_context():
        name = db.engine.url.database
        for u in AppUser.query.all():                       # make every email synthetic first
            u.user_email = f"user{u.user_id}@a.test"
        db.session.commit()
        with pytest.raises(demo_evidence.Refused, match=_expect(name, "demo company")):
            demo_evidence.check_target(db, models, {"PROSHIFTS_DISPOSABLE_DB": name})


# ── Compose smoke script ─────────────────────────────────────────────────────────────────────
@pytest.fixture
def smoke_copy(tmp_path):
    """A throwaway copy of the files the script needs, plus a fake docker that logs its calls."""
    root = tmp_path / "repo"
    (root / "deploy").mkdir(parents=True)
    shutil.copy(REPO / "deploy" / "compose-smoke.sh", root / "deploy")
    shutil.copy(REPO / "docker-compose.yml", root)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "docker.log"
    fake = bin_ / "docker"
    fake.write_text(textwrap.dedent(f"""\
        #!/usr/bin/env bash
        echo "$@" >> {log}
        case "$1 $2" in
          "context show") echo default ;;
          "compose up") exit 17 ;;            # fail the first real step on purpose
        esac
        exit 0
    """))
    fake.chmod(0o755)
    return root, bin_, log


def _run(root, bin_, extra_env):
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(root), **extra_env}
    return subprocess.run(["bash", str(root / "deploy" / "compose-smoke.sh")], cwd=root, env=env,
                          capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("var", ["DATABASE_URL", "POSTGRES_PASSWORD", "JWT_SECRET_KEY", "DOCKER_HOST",
                                 "COMPOSE_PROJECT_NAME"])
def test_p10_smoke_refuses_inherited_settings_before_any_docker_call(smoke_copy, var):
    root, bin_, log = smoke_copy
    r = _run(root, bin_, {var: "inherited-value"})
    assert r.returncode == 3, (r.returncode, r.stdout, r.stderr)
    assert var in r.stderr
    assert not log.exists(), log.read_text()                 # docker never called
    assert not (root / ".env").exists()


def test_p10_smoke_refuses_a_non_default_docker_context(smoke_copy):
    root, bin_, log = smoke_copy
    fake = bin_ / "docker"
    fake.write_text(fake.read_text().replace('echo default', 'echo remote-prod'))
    r = _run(root, bin_, {})
    assert r.returncode == 4, (r.returncode, r.stderr)
    assert [l.split()[:2] for l in log.read_text().splitlines()] == [["context", "show"]]


def test_p10_smoke_uses_a_unique_project_and_cleans_up_only_that_project(smoke_copy):
    root, bin_, log = smoke_copy
    r1 = _run(root, bin_, {})
    calls1 = log.read_text()
    log.unlink()
    r2 = _run(root, bin_, {})
    calls2 = log.read_text()
    assert r1.returncode != 0 and r2.returncode != 0          # the fake `compose up` fails
    p1 = next(l for l in r1.stdout.splitlines() if l.startswith("Compose project for this run:")).split(": ")[1]
    p2 = next(l for l in r2.stdout.splitlines() if l.startswith("Compose project for this run:")).split(": ")[1]
    assert p1 != p2 and p1.startswith("proshifts-smoke-") and p1 != "proshifts-smoke"
    # Teardown: compose down for this project (COMPOSE_PROJECT_NAME is exported), and a volume
    # check filtered by this project's label only. No blanket `docker volume rm` or prune.
    assert "compose down -v --remove-orphans" in calls1
    assert f"label=com.docker.compose.project={p1}" in calls1
    assert "prune" not in calls1 + calls2 and "volume rm" not in calls1 + calls2
    assert not (root / ".env").exists()                      # throwaway .env removed


def test_p10_smoke_redacts_generated_secrets_from_failure_output(smoke_copy):
    root, bin_, log = smoke_copy
    fake = bin_ / "docker"
    # `compose logs` echoes the .env, as a misconfigured service might
    fake.write_text(fake.read_text().replace('esac', '  "compose logs") cat .env ;;\nesac'))
    r = _run(root, bin_, {})
    assert "POSTGRES_PASSWORD=[redacted]" in r.stdout + r.stderr, r.stdout[-800:]
    secret_lines = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("JWT_SECRET_KEY=")]
    assert secret_lines and all(l == "JWT_SECRET_KEY=[redacted]" for l in secret_lines)
