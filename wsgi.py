"""WSGI entry point for a separately secured production deployment."""
from bankpropensity.web import create_app

app = create_app()
