# Obrasys

Sistema web de gestão de obras, medições contratuais, controle de estoque por obra, recebimento de NF-e (XML), Diário de Obras (RDO), exportações (Boletim Excel / Sienge) e propostas de energia solar.

## Arquitetura e Módulos

Aplicação Django 5.2 + PostgreSQL 17 servida com **Gunicorn** e **WhiteNoise**:

| Módulo | Responsabilidade |
|---|---|
| `core` | Clientes, obras, localizações/templates de locais e etapas EAP |
| `catalog` | Unidades SI, disciplinas, itens de orçamento (EAP), materiais adicionais e importação CSV |
| `pricing` | Índices econômicos (INCC) e regras de reajuste contratual por obra |
| `billing` | Períodos de medição, lançamentos individuais/lote/ambiente, workflow, excedentes e pagamentos |
| `stock` | Catálogo de materiais, saldos, movimentações, recebimento via XML de NF-e, saídas, relatórios e integração com medições |
| `rdo` | Diário de Obras (equipes, atividades, materiais, ocorrências) e exportação XLSX |
| `exports` | Boletim de Medição XLSX e planilhas Sienge (Snapshot e Mestre) |
| `api` | API REST (Django REST Framework) para consulta de obras, medições e RDOs |
| `solar` | Simulador e gerador de propostas de energia solar |
| `utils` | Utilitários compartilhados de caminhos, planilhas (CSV/XLSX/decimais) e salvamento atômico |

## Requisitos

- **Docker** + **Docker Compose** (recomendado para rodar o sistema completo)
- **Python 3.12+** (opcional, para execução de testes locais em SQLite)

## Configuração de Ambiente

1. Copie o arquivo de exemplo e ajuste suas credenciais:
   ```bash
   cp .env.example .env
   ```
2. Principais variáveis de ambiente:
   - `DJANGO_SECRET_KEY`: chave secreta obrigatória (em produção use >= 50 caracteres aleatórios).
   - `DJANGO_DEBUG`: `1` para desenvolvimento/desktop, `0` para produção.
   - `DJANGO_ALLOWED_HOSTS`: hosts permitidos separados por vírgula.
   - `DJANGO_CSRF_TRUSTED_ORIGINS`: origens HTTPS confiáveis em produção (ex.: `https://obrasys.suaempresa.com.br`).
   - `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`: conexão PostgreSQL.
   - `OBRASYS_LOCAL_DB` (opcional no `.env.desktop`): sobrescreve o nome do banco local tanto no container `db` quanto no `web`.
   - `GUNICORN_WORKERS`, `GUNICORN_TIMEOUT`, `PORT`: parâmetros do servidor WSGI.

> Em produção (`DJANGO_DEBUG=0`), o Obrasys ativa automaticamente `SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_HSTS_SECONDS=31536000` e `SECURE_PROXY_SSL_HEADER`.

## Executando com Docker

### Modo padrão (Docker Compose)
```bash
docker compose up -d --build
```
A aplicação estará disponível em `http://127.0.0.1:8000/`. O container executa `migrate --noinput`, `collectstatic --noinput` e inicia o **Gunicorn**.

### Modo Desktop (Windows)
```powershell
.\desktop\Start-Obrasys.ps1
```
O launcher inicia o Docker Desktop (se necessário), sobe os containers com `docker-compose.desktop.yml`, executa backup automático (`pg_dump`) em `backups/local/` mantendo as 7 cópias mais recentes, e abre a aplicação no Edge/Chrome (ou no navegador padrão).

Parâmetros opcionais do launcher:
- `-CheckOnly`: valida disponibilidade sem abrir navegador.
- `-SkipBackup`: pula o backup automático nesta inicialização.
- `-BackupRetention <N>`: define quantos dumps locais manter (padrão: `7`).

## Testes Automatizados e Verificações

### Suíte local (SQLite em memória — sem necessidade de variáveis do Postgres)
```bash
cd app
python manage.py test --settings=config.test_settings --noinput
```

### Suíte completa em PostgreSQL 17 (Docker)
```bash
docker compose exec -T web python manage.py test --settings=config.postgres_test_settings --noinput
```

### Checagem de migrations e checklist de produção
```bash
cd app
python manage.py makemigrations --check --dry-run --settings=config.test_settings
DJANGO_DEBUG=0 DJANGO_SECRET_KEY='sua-chave-de-50-caracteres-aleatorios-de-producao!!' \
  DJANGO_ALLOWED_HOSTS='obrasys.exemplo.com' \
  POSTGRES_DB=x POSTGRES_USER=x POSTGRES_PASSWORD=x \
  python manage.py check --deploy
```

## Backup e Restauração do Banco (PostgreSQL)

### Gerar backup manual
```bash
docker compose exec -T db sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > backups/local/manual.dump
```

### Restaurar backup
```bash
cat backups/local/manual.dump | docker compose exec -T db sh -c 'pg_restore --clean --if-exists -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```
