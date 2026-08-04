# CORE

CORE es un second brain personal, offline y local-first. Funciona con Flask, SQLite y archivos Markdown compatibles con Obsidian.

## Despliegue en Vercel

La versión cloud usa **Postgres** mediante la variable `DATABASE_URL`; SQLite no sirve en Vercel porque el disco de las funciones es efímero. En Vercel, creá o conectá una base Postgres (por ejemplo Neon desde el Marketplace) y agregá su cadena de conexión como `DATABASE_URL` para **Production**, **Preview** y **Development**.

Después importá el repositorio `AgustinPose/CORE` en Vercel. La plataforma detecta `app.py` como aplicación Flask y ejecuta las migraciones seguras al iniciar. No hace falta comando de build.

Para desarrollo cloud local:

```bash
export DATABASE_URL='postgresql://...'
pip install -r requirements.txt
python app.py
```

Sin `DATABASE_URL`, CORE conserva SQLite en `data/core.db` para desarrollo local.

### IA con Ollama, más adelante

Ollama no puede ejecutarse dentro de Vercel. CORE podrá llamar a una instancia externa y privada de Ollama mediante una variable `CORE_OLLAMA_URL`; lo correcto es alojarla en tu Mac o un servidor con GPU y protegerla antes de exponerla a Vercel.

## Ejecutar en macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python scripts/init_db.py
./scripts/dev.sh
```

Abrí `http://127.0.0.1:5050`. Para pruebas: `python -m unittest discover -s tests`.

## Ejecutar en Termux (Android)

```bash
pkg install python git
git clone <tu-repositorio> CORE && cd CORE
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/init_db.py
./scripts/dev.sh
```

Abrí `http://127.0.0.1:5050` en el navegador de la tablet y elegí “Agregar a pantalla de inicio”. Todo queda en `data/core.db`. Para utilizar otro puerto: `CORE_PORT=8080 python app.py`.

Por defecto el servidor sólo escucha en localhost. Para una red local consciente y controlada, usá `CORE_HOST=0.0.0.0 CORE_PORT=5050 python app.py`; no expongas ese puerto a Internet.

## Datos, exportación y backup

Desde **Más** se puede descargar JSON, Markdown (un ZIP que abre como vault de Obsidian) o un ZIP combinado. `./scripts/backup.sh` deja un backup fechado en `data/backups/` sin enviar datos a ningún servicio.

La restauración está diseñada para no sobrescribir la base actual automáticamente. Importá un JSON o el ZIP de CORE con `./scripts/restore.sh core-backup.json`; el script pide confirmación y agrega las notas a la base existente. Para reemplazar por completo los datos, usando una confirmación explícita: `./scripts/restore.sh --replace core-export.zip`. Para importar un vault de Obsidian completo de forma recursiva: `python scripts/import_markdown.py /ruta/al/vault`. La API también admite `POST /api/import/json`, `POST /api/restore/json` y `POST /api/import/markdown` (archivos adjuntos) para importación programática.
