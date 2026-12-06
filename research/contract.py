"""Versioned JSON schemas for research package boundaries."""
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from .models import FORMATS

SOURCE_NAMES = frozenset(("Disney Food Blog", "Pokémon TCG", "Epic Games Store", "Amazon Luna (Prime Gaming)", "Old School RuneScape"))

def validate_document(name, document):
    schema = json.loads(Path(__file__).with_name(name + ".schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema, format_checker=FORMATS).validate(document)
    return document
