/*
 * Feather Connect's iFlow "fcon": the check of each call against its entry point's allow-list.
 *
 * checkCall runs first on each entry point. The Content Modifier "Parameters" before it sets the
 * exchange properties fcon.entryPoint ("read" or "write"), fcon.allowList (the entry point's
 * calls, "METHOD path" separated by ";"), fcon.version and fcon.sapClient. A call to "_info" is
 * answered here with the iFlow's version and allow-list. A call on the list, its whole path one
 * of the list's (never a key in parentheses, which could reach another API), is passed on to
 * SAP S/4HANA (fcon.route = "pass") with the caller's query, less any option SAP reads itself
 * (sap-...), and CPI's sap-client; any other is answered 403. The caller's X-Correlation-Id
 * becomes the message's application id, so the call can be found in the message monitor.
 * markSap marks SAP's answers, refusals included; the iFlow's own answers are marked "cpi", and
 * routeFailed answers a call SAP S/4HANA could not take (502, 504 for a timeout).
 */
import com.sap.gateway.ip.core.customdev.util.Message
import groovy.json.JsonOutput

Message checkCall(Message message) {
    String entryPoint = message.getProperty("fcon.entryPoint")
    List<String> allowList = calls(message.getProperty("fcon.allowList") as String)
    String method = message.getHeader("CamelHttpMethod", String)
    String path = (message.getHeader("CamelHttpPath", String) ?: "").replaceFirst("^/+", "")
    String correlationId = message.getHeader("X-Correlation-Id", String)
    if (correlationId) {
        message.setHeader("SAP_ApplicationID", correlationId)
    }
    if (path == "_info") {
        String info = JsonOutput.toJson([
            version    : message.getProperty("fcon.version"),
            entry_point: entryPoint,
            allow_list : allowList,
        ])
        return answer(message, 200, "application/json", info)
    }
    if (!allowList.any { allows(it, method, path) }) {
        return answer(message, 403, "text/plain", "The ${entryPoint} entry point's allow-list does not let ${method} ${path} through")
    }
    message.setProperty("fcon.route", "pass")
    message.setProperty("fcon.path", path)
    message.setProperty("fcon.query", withClient(message.getHeader("CamelHttpQuery", String), message.getProperty("fcon.sapClient") as String))
    // The HTTP receiver would add these to the address it is given: SAP would get the path twice.
    ["CamelHttpPath", "CamelHttpQuery", "CamelHttpUri"].each { message.getHeaders().remove(it) }
    return message
}

// Each entry point's exception subprocess: SAP S/4HANA could not be reached (the Cloud Connector,
// the network) or did not answer in time. Answered 502, or 504 for a timeout, as the iFlow's own
// answer, with no internal detail.
Message routeFailed(Message message) {
    Throwable error = message.getProperty("CamelExceptionCaught") as Throwable
    int status = timedOut(error) ? 504 : 502
    String body = status == 504 ? "SAP S/4HANA did not answer in time" : "SAP S/4HANA could not be reached"
    message.setHeader("CamelHttpResponseCode", status)
    message.setHeader("Content-Type", "text/plain")
    message.setHeader("X-Fcon-Source", "cpi")
    message.setBody(body)
    return message
}

// Whether the failure, or one of its causes, is a timeout.
boolean timedOut(Throwable error) {
    for (Throwable each = error; each != null; each = each.cause == each ? null : each.cause) {
        if (each instanceof java.net.SocketTimeoutException || each.class.simpleName.contains("Timeout")) {
            return true
        }
    }
    return false
}

Message markSap(Message message) {
    message.setHeader("X-Fcon-Source", "sap")
    return message
}

List<String> calls(String spelled) {
    return (spelled ?: "").split(";").findAll { it }
}

boolean allows(String call, String method, String path) {
    String[] parts = call.split(" ", 2)
    return parts.length == 2 && method == parts[0] && path == parts[1]
}

// The caller's query with CPI's sap-client: every option SAP reads itself (sap-client, sap-user,
// sap-password, sap-language, ...) the caller sent is dropped first, so only the iFlow sets them.
String withClient(String query, String sapClient) {
    List<String> kept = (query ?: "").split("&").findAll { it && !isSapOption(it) }
    kept << "sap-client=" + URLEncoder.encode(sapClient, "UTF-8")
    return kept.join("&")
}

// Whether a query option's name, URL-decoded, starts with "sap-" in any case; one that can't be
// decoded is dropped too.
boolean isSapOption(String option) {
    String name = option.split("=", 2)[0]
    try {
        name = URLDecoder.decode(name, "UTF-8")
    } catch (IllegalArgumentException ignored) {
        return true
    }
    return name.trim().toLowerCase(Locale.ROOT).startsWith("sap-")
}

Message answer(Message message, int status, String contentType, String body) {
    message.setHeader("CamelHttpResponseCode", status)
    message.setHeader("Content-Type", contentType)
    message.setHeader("X-Fcon-Source", "cpi")
    message.setProperty("fcon.route", "answered")
    message.setBody(body)
    return message
}
