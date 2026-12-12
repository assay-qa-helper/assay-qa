from assay.trackers.keys import AzureKeys, KeyContext

K = AzureKeys()


def test_parse_forms():
    assert [K.parse(r) for r in ("#4521", "4521", "AB#4521", "ab#4521")] == ["4521"] * 4
    assert K.parse("https://dev.azure.com/acme/Proj/_workitems/edit/4521/") == "4521"
    assert K.parse("PROJ-T3") is None and K.parse("acme/r!12") is None


def test_azure_find_false_positives():
    long = "Open the form, see step 3 and the #2 heading below, then save the record and check it twice."
    assert [m.key for m in K.find(long, KeyContext(kind="prompt"))] == ["2"]
    assert K.find("see step 3 and fix it", KeyContext(kind="prompt")) == []
    assert [m.key for m in K.find("story 4521", KeyContext(kind="prompt"))] == ["4521"]
    assert K.find("story 4521", KeyContext(kind="pr")) == []
    assert K.find("PROJ-T12 and a&#39;b", KeyContext()) == []


def test_find_forms_and_display():
    assert [m.key for m in K.find("fixes AB#12 and (#34)", KeyContext())] == ["12", "34"]
    assert [m.key for m in K.find("4521", KeyContext(kind="prompt"))] == ["4521"]
    assert K.display("4521") == "#4521"
    assert K.find("see a/b#12 and 1234567890", KeyContext()) == []


def test_url_quotes_and_from_url_rejects_prs():
    assert K.url("https://dev.azure.com/acme/", "4521") == "https://dev.azure.com/acme/_workitems/edit/4521"
    assert K.url("https://dev.azure.com/acme/P/_boards", "a/b") == "https://dev.azure.com/acme/_workitems/edit/a%2Fb"
    assert K.from_url("https://dev.azure.com/acme/P/_git/r/pullrequest/12") is None
    assert K.from_url("https://dev.azure.com/acme/_workitems/edit/9") == "9"


def test_branch_and_commit_patterns():
    assert K.branch_pattern("4521").search("feature/4521-login")
    assert not K.branch_pattern("4521").search("feature/45210") and not K.branch_pattern("4521").search("v4521x")
    assert K.commit_pattern("4521", "github").search("Fix AB#4521")
    assert not K.commit_pattern("4521", "github").search("Fix #4521")
    assert K.commit_pattern("4521", "azure").search("Fixes #4521")
    assert not K.commit_pattern("4521", "azure").search("Fixes ab#45210")
    assert K.commit_needle("4521") == "#4521"


def test_cli_key():
    assert K.cli_key("az boards work-item update --id 4521 --state Done") == "4521"
    assert K.cli_key("az boards work-item update --id=77") == "77"
    assert K.cli_key("az boards query --wiql x") is None


def test_cli_key_reads_quoted_ids():
    assert K.cli_key('az boards work-item update --id "4521" --state Done') == "4521"
    assert K.cli_key("az boards work-item update --id '4521'") == "4521"
    assert K.cli_key("az boards work-item update --id='77'") == "77"
    assert K.cli_key('az boards work-item show --id="9"') == "9"


def test_ids_are_normalised_like_az_reads_them():
    """az and the REST API read `--id 04521` as the integer 4521: so does every key form."""
    assert K.cli_key("az boards work-item update --id 04521 --state Done") == "4521"
    assert K.cli_key("az boards work-item delete --id '0077' --yes") == "77"
    assert K.parse("004521") == "4521" and K.parse("#04521") == "4521" and K.parse("AB#0045") == "45"
    assert [m.key for m in K.find("fixes AB#0012 and #034", KeyContext())] == ["12", "34"]
    assert [m.key for m in K.find("story 04521", KeyContext(kind="prompt"))] == ["4521"]
    assert K.at_start("#04521 title") == "4521"
    assert K.from_url("https://dev.azure.com/acme/_workitems/edit/0009") == "9"


def test_cli_key_reads_delete_and_relation_commands():
    assert K.cli_key("az boards work-item delete --id 4521 --yes") == "4521"
    assert K.cli_key("az boards work-item relation add --id 4521 --relation-type parent --target-id 1") == "4521"
    assert K.cli_key('az boards work-item relation remove --id "4521" --relation-type parent --target-id 1') == "4521"


def test_only_ascii_digits_are_ids():
    arabic = "٤٥"  # Arabic-Indic digits 4 and 5
    assert K.parse(arabic) is None and K.parse("#" + arabic) is None
    assert K.find("see #" + arabic, KeyContext()) == []
    assert K.cli_key("az boards work-item update --id " + arabic) is None
