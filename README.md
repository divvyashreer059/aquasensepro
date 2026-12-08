# AquaSense - Smart Community Water Consumption Intelligence

## Folders
- app.py: database tables, calculations and pages
- templates/: HTML pages
- static/style.css: design
- requirements.txt: Python packages

## Run on your computer (install Python 3.10 or newer first)
Open a terminal inside this folder.

Windows (Command Prompt):

    python -m venv venv
    venv\Scripts\activate

Mac / Linux:

    python3 -m venv venv
    source venv/bin/activate

Then:

    pip install -r requirements.txt
    flask --app app seed      (optional demo data)
    flask --app app run

Open http://127.0.0.1:5000
To start again with an empty database, stop the app and delete instance/aquasense.db.

## Put it online (GitHub + Render)
1. Create a GitHub repository. Upload everything in this folder except venv and instance,
   keeping the templates and static folders. app.py must be at the top level.
2. On render.com: New > Postgres > Free. Copy its Internal Database URL.
3. New > Web Service > choose your repository, in the same region as the database.
   - Build command: pip install -r requirements.txt
   - Start command: gunicorn app:app
     (for demo data use: flask --app app seed && gunicorn app:app)
   - Instance type: Free
4. Add environment variables:
   - DATABASE_URL = the Internal Database URL
   - SECRET_KEY = any long random text
   - APP_PASSWORD = a password you choose (any username works at the login box)
5. Deploy and open the link Render gives you.

Free plan limits: the site sleeps after 15 idle minutes (about 1 minute to wake).
The free database expires 30 days after creation. Details: https://render.com/docs/free
