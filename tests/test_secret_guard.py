import pytest

from kopiboard.secret_guard import contains_secret, mask

SECRETS = [
    "AKIAIOSFODNN7EXAMPLQ",
    "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
    "sk-ant-api03-" + "x" * 10 + "Ab12Cd34Ef56Gh78Ij90",
    "sk-proj-Ab12Cd34Ef56Gh78Ij90Kl12Mn34",
    "xoxb-1234567890-abcdefghijkl",
    "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----",
    "postgres://admin:hunter22@db.internal:5432/app",
    "DB_PASSWORD=Tr0ub4dor&3xyz",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    "here is my token: 9fQ2xLm7Vb3Kp8Rt1Zw4Yc6Hn0Jd5Ga",
]

SAFE = [
    "docker run -p 8080:80 -v $(pwd):/app nginx:latest",
    "git commit -m 'fix flaky test in sync client'",
    "https://github.com/pavan-kumar-v-pkv/kopiboard/blob/main/README.md",
    "password = os.environ['DB_PASSWORD']",
    "API_KEY=<your-api-key>",
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "Meeting moved to Thursday 4pm, room Kaveri",
    "SELECT user_id, count(*) FROM orders WHERE created_at > now() - interval '7 days' GROUP BY 1;",
    "550e8400-e29b-41d4-a716-446655440000",
]


@pytest.mark.parametrize("text", SECRETS)
def test_detects_secrets(text):
    assert contains_secret(text), text


@pytest.mark.parametrize("text", SAFE)
def test_allows_normal_text(text):
    assert not contains_secret(text), text


def test_mask_keeps_context_but_hides_value():
    out = mask("export GITHUB_TOKEN=ghp_a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8 && make")
    assert "ghp_a1B2c3" not in out
    assert out.startswith("export GITHUB_TOKEN=") and out.endswith("&& make")
