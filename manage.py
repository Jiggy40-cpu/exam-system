from app import app, db
from flask_migrate import Migrate
from flask.cli import FlaskGroup

# Initialize Migrate
migrate = Migrate(app, db)

# Use FlaskGroup to allow flask CLI commands
cli = FlaskGroup(app)

if __name__ == '__main__':
    cli()

