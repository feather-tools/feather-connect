"""The iFlow archive the customer imports into SAP Integration Suite, built from the package's source (design 7).

Spec: sap-s4-cpi-connector, "The package builds the iFlow archive with both allow-lists" and
"Postings reach SAP as the write side's own user"; sap-s4-cpi-writes' design decision 7. CPI itself can't
run here: the tests check the archive's files, its parameters, and the flow's entry points; the
owner checks once in a CPI sandbox that it imports and runs (design decision 7).
"""

import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from fcon_connector_sap_s4_cpi.allow_list import ALLOW_LIST
from fcon_connector_sap_s4_cpi.iflow import build
from fcon_sdk.boundary.web import TIMEOUT_S

IFLOW = "src/main/resources/scenarioflows/integrationflow/fcon.iflw"
BPMN = "{http://www.omg.org/spec/BPMN/20100524/MODEL}"


@pytest.fixture
def archive(tmp_path: Path) -> zipfile.ZipFile:
    out = tmp_path / "fcon-iflow.zip"
    build(out)
    return zipfile.ZipFile(out)


def _parameters(archive: zipfile.ZipFile) -> dict[str, str]:
    lines = archive.read("src/main/resources/parameters.prop").decode("iso-8859-1").splitlines()
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


def _properties(element: ET.Element) -> dict[str, str]:
    return {
        prop.findtext("key", ""): prop.findtext("value", "")
        for prop in element.iter("{http:///com.sap.ifl.model/Ifl.xsd}property")
    }


def test_the_archive_holds_the_iflow_project_as_cpi_imports_it(archive: zipfile.ZipFile):
    assert sorted(archive.namelist()) == [
        ".project",
        "META-INF/MANIFEST.MF",
        "metainfo.prop",
        "src/main/resources/parameters.prop",
        "src/main/resources/parameters.propdef",
        "src/main/resources/scenarioflows/integrationflow/fcon.iflw",
        "src/main/resources/script/allow_list.groovy",
    ]


def test_the_read_entry_point_lets_through_exactly_the_packages_reads(archive: zipfile.ZipFile):
    assert _parameters(archive)["READ_ALLOW_LIST"].split(";") == list(ALLOW_LIST.read)


def test_the_write_entry_point_lets_through_exactly_the_packages_postings(archive: zipfile.ZipFile):
    assert _parameters(archive)["WRITE_ALLOW_LIST"].split(";") == list(ALLOW_LIST.write)


def test_the_iflow_says_the_version_the_package_needs(archive: zipfile.ZipFile):
    assert _parameters(archive)["IFLOW_VERSION"] == ALLOW_LIST.iflow_version


def test_the_bundles_version_is_the_iflows(archive: zipfile.ZipFile):
    manifest = archive.read("META-INF/MANIFEST.MF").decode()

    assert f"Bundle-Version: {ALLOW_LIST.iflow_version}" in manifest.splitlines()


def test_every_parameter_the_flow_uses_is_defined_and_given(archive: zipfile.ZipFile):
    flow = archive.read(IFLOW).decode()
    defined = ET.fromstring(archive.read("src/main/resources/parameters.propdef"))  # noqa: S314  # the package's own file

    used = {name for name in _parameters(archive) if "{{" + name + "}}" in flow}
    assert used == set(_parameters(archive)) == {each.findtext("name") for each in defined.iter("parameter")}


def test_each_entry_point_is_an_https_sender_with_its_own_role(archive: zipfile.ZipFile):
    flow = ET.fromstring(archive.read(IFLOW))  # noqa: S314  # the package's own file
    senders = [
        _properties(each)
        for each in flow.iter(f"{BPMN}messageFlow")
        if _properties(each).get("ComponentType") == "HTTPS"
    ]

    assert sorted((each["urlPath"], each["userRole"]) for each in senders) == [
        ("/fcon/read/*", "fcon.read"),
        ("/fcon/write/*", "fcon.write"),
    ]


def test_each_entry_point_calls_sap_through_the_cloud_connector(archive: zipfile.ZipFile):
    flow = ET.fromstring(archive.read(IFLOW))  # noqa: S314  # the package's own file
    receivers = [
        _properties(each)
        for each in flow.iter(f"{BPMN}messageFlow")
        if _properties(each).get("ComponentType") == "HTTP"
    ]

    assert [each["proxyType"] for each in receivers] == ["sapcc", "sapcc"]


def test_the_command_writes_the_archive_where_it_is_told(tmp_path: Path):
    out = tmp_path / "fcon-iflow.zip"

    ran = subprocess.run(
        [sys.executable, "-m", "fcon_connector_sap_s4_cpi.iflow", str(out)], capture_output=True, text=True, check=True
    )

    assert zipfile.is_zipfile(out) and ran.stdout == f"wrote the iFlow archive {out}\n"


def _script(archive: zipfile.ZipFile) -> str:
    return archive.read("src/main/resources/script/allow_list.groovy").decode()


def test_the_iflows_allow_list_check_takes_a_whole_path_alone(archive: zipfile.ZipFile):
    script = _script(archive)  # CPI's Groovy can't run here: the check is read in its source

    assert "method == parts[0] && path == parts[1]" in script
    assert "KEY" not in script and "Pattern" not in script


def test_the_iflow_drops_every_query_option_sap_reads_itself_before_adding_its_client(archive: zipfile.ZipFile):
    script = _script(archive)

    assert 'kept = (query ?: "").split("&").findAll { it && !isSapOption(it) }' in script
    assert 'URLDecoder.decode(name, "UTF-8")' in script
    assert '.toLowerCase(Locale.ROOT).startsWith("sap-")' in script


@pytest.mark.parametrize("process", ["Process_Read", "Process_Write"])
def test_each_entry_point_answers_a_failed_route_through_route_failed(archive: zipfile.ZipFile, process: str):
    flow = ET.fromstring(archive.read(IFLOW))  # noqa: S314  # the package's own file
    steps = flow.find(f"{BPMN}process[@id='{process}']")
    assert steps is not None
    [handler] = [each for each in steps.findall(f"{BPMN}subProcess") if each.get("triggeredByEvent") == "true"]
    [start] = handler.iter(f"{BPMN}startEvent")
    [script] = handler.iter(f"{BPMN}callActivity")
    [end] = handler.iter(f"{BPMN}endEvent")
    flows = {(each.get("sourceRef"), each.get("targetRef")) for each in handler.iter(f"{BPMN}sequenceFlow")}

    assert start.find(f"{BPMN}errorEventDefinition") is not None
    assert (_properties(script)["script"], _properties(script)["scriptFunction"]) == (
        "allow_list.groovy",
        "routeFailed",
    )
    assert flows == {(start.get("id"), script.get("id")), (script.get("id"), end.get("id"))}


def test_a_failed_route_is_answered_502_or_504_for_a_timeout_marked_as_cpis(archive: zipfile.ZipFile):
    script = _script(archive)

    assert "Message routeFailed(Message message)" in script
    assert "timedOut(error) ? 504 : 502" in script


def test_the_callers_path_is_not_left_for_the_receiver_to_add_again(archive: zipfile.ZipFile):
    assert '["CamelHttpPath", "CamelHttpQuery", "CamelHttpUri"].each { message.getHeaders().remove(it) }' in _script(
        archive
    )


def test_the_iflow_gives_up_on_sap_before_the_hub_gives_up_on_the_iflow(archive: zipfile.ZipFile):
    flow = archive.read("src/main/resources/scenarioflows/integrationflow/fcon.iflw").decode()
    waits_ms = [int(each) for each in re.findall(r"<key>httpRequestTimeout</key>\s*<value>(\d+)</value>", flow)]

    assert len(waits_ms) == 2 and max(waits_ms) < TIMEOUT_S * 1000  # its 504 reaches the hub, marked as CPI's


# The properties CPI's own exports of an iFlow give these adapters: one CPI does not know, it ignores.
SENDER = {
    "ComponentType", "Description", "ComponentNS", "Name", "TransportProtocolVersion", "ComponentSWCVName",
    "urlPath", "userRole", "senderAuthType", "xsrfProtection", "maximumBodySize", "MessageProtocol", "ComponentSWCVId",
    "direction", "componentVersion", "system", "TransportProtocol", "cmdVariantUri", "MessageProtocolVersion",
}  # fmt: skip
RECEIVER = {
    "ComponentType", "Description", "ComponentNS", "Name", "TransportProtocolVersion", "ComponentSWCVName",
    "httpAddressWithoutQuery", "httpAddressQuery", "httpMethod", "httpShouldSendBody", "proxyType", "locationID",
    "authenticationMethod", "credentialName", "httpRequestTimeout", "throwExceptionOnFailure", "enableMPLAttachments",
    "allowedRequestHeaders", "allowedResponseHeaders", "MessageProtocol", "ComponentSWCVId", "direction",
    "componentVersion", "system", "TransportProtocol", "cmdVariantUri", "MessageProtocolVersion",
}  # fmt: skip


@pytest.mark.parametrize(("direction", "known"), [("Sender", SENDER), ("Receiver", RECEIVER)])
def test_each_adapter_has_the_properties_cpi_knows(archive: zipfile.ZipFile, direction: str, known: set[str]):
    flow = ET.fromstring(archive.read(IFLOW))  # noqa: S314  # the package's own file
    adapters = [_properties(each) for each in flow.iter(f"{BPMN}messageFlow")]

    found = [set(each) for each in adapters if each["direction"] == direction]
    assert found == [known, known]


def _receiver(archive: zipfile.ZipFile, entry_point: str) -> dict[str, str]:
    """The properties of the receiver that calls SAP for `entry_point` ("Read", "Write")."""
    flow = ET.fromstring(archive.read(IFLOW))  # noqa: S314  # the package's own file
    [found] = [
        each for each in flow.iter(f"{BPMN}messageFlow") if each.get("id") == f"MessageFlow_Receiver{entry_point}"
    ]
    return _properties(found)


@pytest.mark.parametrize("entry_point", ["Read", "Write"])
def test_each_receiver_finds_the_cloud_connector_and_keeps_saps_answers_out_of_the_log(
    archive: zipfile.ZipFile, entry_point: str
):
    receiver = _receiver(archive, entry_point)

    assert receiver["locationID"] == "{{CLOUD_CONNECTOR_LOCATION_ID}}"
    assert receiver["enableMPLAttachments"] == "false"  # SAP's answers stay out of CPI's message log


def test_the_read_receiver_passes_only_the_headers_of_a_read(archive: zipfile.ZipFile):
    receiver = _receiver(archive, "Read")

    assert receiver["allowedRequestHeaders"] == "Accept|Content-Type|If-Match|X-Correlation-Id"
    assert receiver["allowedResponseHeaders"] == "Content-Type|ETag|sap-message"


def test_the_write_receiver_passes_the_security_token_and_session_both_ways(archive: zipfile.ZipFile):
    receiver = _receiver(archive, "Write")

    assert receiver["allowedRequestHeaders"] == "Accept|Content-Type|If-Match|X-Correlation-Id|X-CSRF-Token|Cookie"
    assert receiver["allowedResponseHeaders"] == "Content-Type|ETag|sap-message|X-CSRF-Token|Set-Cookie|Location"


def test_the_write_receiver_sends_the_body_posted(archive: zipfile.ZipFile):
    assert (_receiver(archive, "Write")["httpShouldSendBody"], _receiver(archive, "Read")["httpShouldSendBody"]) == (
        "true",
        "false",
    )


def test_the_flow_lets_the_security_token_and_session_in_from_the_hub(archive: zipfile.ZipFile):
    flow = ET.fromstring(archive.read(IFLOW))  # noqa: S314  # the package's own file
    settings = flow.find(f"{BPMN}collaboration/{BPMN}extensionElements")  # the flow's own, not its adapters'
    assert settings is not None
    allowed = _properties(settings)["allowedHeaderList"]

    assert {"X-CSRF-Token", "Cookie"} <= set(allowed.split("|"))


def test_the_write_entry_point_calls_sap_as_the_write_user_and_the_read_entry_point_as_the_read_user(
    archive: zipfile.ZipFile,
):
    assert (_receiver(archive, "Write")["credentialName"], _receiver(archive, "Read")["credentialName"]) == (
        "{{S4_WRITE_CREDENTIAL}}",
        "{{S4_CREDENTIAL}}",
    )


def test_the_write_user_is_named_fcon_s4_write_until_the_customer_names_another(archive: zipfile.ZipFile):
    assert (_parameters(archive)["S4_WRITE_CREDENTIAL"], _parameters(archive)["S4_CREDENTIAL"]) == (
        "FCON_S4_WRITE",
        "FCON_S4_READ",
    )
