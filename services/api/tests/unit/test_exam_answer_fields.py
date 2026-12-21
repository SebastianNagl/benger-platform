"""The exam answer tags are platform field types (core 2.132): an exam
project's label config validates and lists its fields without any extension
package registering them."""

import pytest

from exam_answer import EXAM_FIELD_TAGS, EXAM_PREDICTION_FIELDS, EXAM_REFERENCE_FIELDS
from services.label_config.parser import LabelConfigParser
from services.label_config.validator import LabelConfigValidator

EXAM_CONFIG = """<View>
  <Header value="Angabe"/>
  <Angabe name="angabe" value="$sachverhalt" toName="sachverhalt"
          bearbeitervermerk="$bearbeitervermerk"
          zusatzmaterial="$zusatzmaterial"
          linkedTo="gliederung">
    <Label value="Wichtig" background="#fef08a"/>
  </Angabe>
  <Header value="Notizen"/>
  <Notizen name="notizen" toName="sachverhalt"/>
  <Header value="Gliederung"/>
  <Gliederung name="gliederung" toName="sachverhalt" required="true"/>
  <Header value="Lösung"/>
  <Loesung name="loesung" toName="sachverhalt" linkedTo="gliederung" required="true"/>
</View>"""


@pytest.fixture(autouse=True)
def _no_extension_types(monkeypatch):
    # Whatever an earlier test registered, the platform must not need it.
    monkeypatch.setattr(LabelConfigValidator, "_EXTENSION_FIELD_TYPES", set())
    monkeypatch.setattr(LabelConfigValidator, "_EXTENSION_NAMED_FIELD_TYPES", set())
    monkeypatch.setattr(LabelConfigParser, "_EXTENSION_FIELD_TYPES", set())


def test_the_names():
    assert EXAM_FIELD_TAGS == ("Angabe", "Notizen", "Gliederung", "Loesung")
    assert EXAM_PREDICTION_FIELDS == ("loesung",)
    assert EXAM_REFERENCE_FIELDS == ("task.musterloesung",)


def test_an_exam_config_validates_without_an_extension():
    ok, errors = LabelConfigValidator.validate(EXAM_CONFIG)
    assert ok, errors


@pytest.mark.parametrize("tag", EXAM_FIELD_TAGS)
def test_each_tag_needs_a_name(tag):
    ok, errors = LabelConfigValidator.validate(f'<View><{tag} toName="x"/></View>')
    assert not ok
    assert errors


def test_the_parser_lists_the_answer_fields():
    names = LabelConfigParser.extract_field_names(EXAM_CONFIG)
    assert {"angabe", "notizen", "gliederung", "loesung"} <= set(names)
    assert set(EXAM_PREDICTION_FIELDS) <= set(names)
