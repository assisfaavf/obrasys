import os
from pathlib import Path
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase


class DeploymentAndInfraSettingsTests(SimpleTestCase):
    def test_locale_timezone_static_whitenoise_and_logging_defaults(self):
        self.assertEqual(settings.LANGUAGE_CODE, "pt-br")
        self.assertEqual(settings.TIME_ZONE, "America/Fortaleza")
        self.assertTrue(settings.USE_TZ)
        self.assertIsNotNone(settings.STATIC_ROOT)
        self.assertIn("whitenoise.middleware.WhiteNoiseMiddleware", settings.MIDDLEWARE)
        self.assertEqual(
            settings.MIDDLEWARE.index("whitenoise.middleware.WhiteNoiseMiddleware"),
            settings.MIDDLEWARE.index("django.middleware.security.SecurityMiddleware") + 1,
        )
        self.assertIn("console", settings.LOGGING.get("handlers", {}))

    def test_test_settings_runs_without_postgres_or_secret_env_vars(self):
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("POSTGRES_") and not k.startswith("DJANGO_")
        }
        proc = subprocess.run(
            [sys.executable, "manage.py", "check", "--settings=config.test_settings"],
            cwd=str(settings.BASE_DIR),
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

    def test_production_check_deploy_has_zero_warnings(self):
        prod_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("POSTGRES_") and not k.startswith("DJANGO_")
        }
        prod_env.update(
            {
                "DJANGO_DEBUG": "0",
                "DJANGO_SECRET_KEY": "prod-test-secret-key-with-high-entropy-0123456789!@#$%^&*()",
                "DJANGO_ALLOWED_HOSTS": "obrasys.example.com",
                "POSTGRES_DB": "obrasys_prod",
                "POSTGRES_USER": "obrasys_prod",
                "POSTGRES_PASSWORD": "strong-password-123",
            }
        )
        proc = subprocess.run(
            [sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"],
            cwd=str(settings.BASE_DIR),
            env=prod_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

    def test_docker_and_repo_hygiene_files_match_production_standards(self):
        repo_root = settings.BASE_DIR.parent
        dockerfile_path = repo_root / "Dockerfile"
        desktop_compose_path = repo_root / "docker-compose.desktop.yml"
        gitignore_path = repo_root / ".gitignore"

        if not dockerfile_path.exists():
            self.skipTest("Arquivos de raiz do repositorio nao estao montados dentro do container.")

        dockerfile = dockerfile_path.read_text(encoding="utf-8")
        self.assertIn("gunicorn config.wsgi:application", dockerfile)
        self.assertIn("collectstatic --noinput", dockerfile)
        self.assertNotIn("runserver", dockerfile)

        desktop_compose = desktop_compose_path.read_text(encoding="utf-8")
        self.assertEqual(desktop_compose.count("POSTGRES_DB: ${OBRASYS_LOCAL_DB:-${POSTGRES_DB}}"), 2)

        gitignore = gitignore_path.read_text(encoding="utf-8")
        for pattern in ("/desktop/installed/", "/.tmp/", "/outputs/", "*.dump"):
            self.assertIn(pattern, gitignore)
