from dotenv import load_dotenv
load_dotenv(override=True)

from app import create_app, db

app = create_app()

with app.app_context():
    print("Creating database tables...")
    db.create_all()
    print("Done.")
