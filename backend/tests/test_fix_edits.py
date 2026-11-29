import pytest

from app.fixes import edits
from app.fixes.edits import EditRejected, FileState

WORKFLOW = """name: Deploy staging

# Manual-only until the staging server exists. To deploy on every merge, add back:
#   push:
#     branches: [main]
on:
  workflow_dispatch:

jobs:
  deploy:
    runs-on: ubuntu-latest
    environment: staging
"""


def _file(path="deploy.yml", real=WORKFLOW, redacted=None):
    return {path: FileState(path=path, real=real, redacted=redacted if redacted is not None else real)}


def test_a_valid_edit_is_applied_to_the_real_file_and_diffed():
    files = _file()
    done, patch = edits.build(files, [{"path": "deploy.yml", "search": "on:\n  workflow_dispatch:\n",
                                        "replace": "on:\n  workflow_dispatch:\n  push:\n    branches: [main]\n"}])
    assert "push:\n    branches: [main]" in done[0].new_real
    assert "+  push:" in patch and patch.startswith("--- a/deploy.yml")


def test_the_chat_answers_broken_yaml_is_refused():
    # The suggested file turned comment lines into code: it doesn't parse.
    broken = "Manual-only until the staging server exists. To deploy on every merge, add back:\npush:\nbranches: [main]\non: [push\n"
    with pytest.raises(EditRejected, match="no longer parses"):
        edits.build(_file(), [{"path": "deploy.yml", "search": WORKFLOW.split("on:")[0], "replace": broken}])


def test_text_that_was_redacted_cannot_be_edited():
    real = 'OWNER = "Priya Raman"\nRETRIES = 3\n'
    redacted = 'OWNER = "<PERSON_1>"\nRETRIES = 3\n'
    with pytest.raises(EditRejected, match="redacted"):
        edits.build(_file("app.py", real, redacted), [{"path": "app.py", "search": 'OWNER = "<PERSON_1>"', "replace": 'OWNER = "x"'}])
    # Text around it is fine, and the real name is kept.
    done, _ = edits.build(_file("app.py", real, redacted), [{"path": "app.py", "search": "RETRIES = 3", "replace": "RETRIES = 5"}])
    assert done[0].new_real == 'OWNER = "Priya Raman"\nRETRIES = 5\n'


def test_placeholders_and_secrets_never_go_into_real_files():
    with pytest.raises(EditRejected, match="placeholder"):
        edits.build(_file(), [{"path": "deploy.yml", "search": "runs-on: ubuntu-latest", "replace": "runs-on: <HOST>"}])
    with pytest.raises(EditRejected, match="secret"):
        edits.build(_file(), [{"path": "deploy.yml", "search": "runs-on: ubuntu-latest",
                               "replace": "runs-on: ubuntu-latest\n    env:\n      TOKEN: ghp_" + "a" * 36}])


@pytest.mark.parametrize("edit, why", [
    ({"path": "other.yml", "search": "x", "replace": "y"}, "not one of the files"),
    ({"path": "deploy.yml", "search": "  ", "replace": "y"}, "doesn.t say"),
    ({"path": "deploy.yml", "search": "", "replace": "y"}, "doesn't say"),
    ({"path": "deploy.yml", "search": "staging", "replace": "prod"}, "appears"),  # more than once
    ({"path": "deploy.yml", "search": "runs-on: ubuntu-latest", "replace": "runs-on: ubuntu-latest"}, "don't change"),
])
def test_unusable_edits_are_refused(edit, why):
    with pytest.raises(EditRejected, match=why):
        edits.build(_file(), [edit])


def test_python_must_still_parse():
    with pytest.raises(EditRejected, match="parses"):
        edits.build(_file("m.py", "x = 1\n"), [{"path": "m.py", "search": "x = 1", "replace": "x = (1"}])


def test_a_quote_with_different_indentation_is_matched_and_reindented():
    # The model dropped the YAML indentation; the file's own lines are used and the new text indented to fit.
    quoted = "on:\nworkflow_dispatch:"
    files = _file()
    done, patch = edits.build(files, [{"path": "deploy.yml", "search": quoted,
                                        "replace": "on:\n  workflow_dispatch:\n  push:\n    branches: [main]"}])
    assert "on:\n  workflow_dispatch:\n  push:\n    branches: [main]\n" in done[0].new_real
    assert done[0].edits[0]["search"] == "on:\n  workflow_dispatch:"  # stored exactly as in the file


def test_indented_blocks_keep_their_relative_indentation():
    real = "jobs:\n  deploy:\n    runs-on: ubuntu-latest\n    environment: staging\n"
    files = _file("d.yml", real)
    done, _ = edits.build(files, [{"path": "d.yml", "search": "runs-on: ubuntu-latest\nenvironment: staging",
                                   "replace": "runs-on: ubuntu-latest\nenvironment: production"}])
    assert done[0].new_real == "jobs:\n  deploy:\n    runs-on: ubuntu-latest\n    environment: production\n"


def test_loose_matching_still_refuses_ambiguous_or_redacted_text():
    real = "a:\n  x: 1\nb:\n  x: 1\n"
    with pytest.raises(EditRejected, match="not exactly once"):
        edits.build(_file("t.yml", real), [{"path": "t.yml", "search": "x: 1", "replace": "x: 2"}])
    real, redacted = "owner:\n  name: Priya\n", "owner:\n  name: <PERSON_1>\n"
    with pytest.raises(EditRejected, match="redacted"):
        edits.build(_file("o.yml", real, redacted), [{"path": "o.yml", "search": "name: <PERSON_1>", "replace": "name: x"}])


def test_a_flattened_quote_and_replacement_get_the_files_structure_back():
    # What failed on a real workflow: the model dropped all indentation in both quote and replacement.
    files = _file()
    done, _ = edits.build(files, [{"path": "deploy.yml", "search": "on:\nworkflow_dispatch:",
                                   "replace": "on:\nworkflow_dispatch:\npush:\n  branches: [main]"}])
    assert "on:\n  workflow_dispatch:\n  push:\n    branches: [main]\n" in done[0].new_real
