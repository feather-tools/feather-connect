/*
 * Feather Connect's iFlow "fcon": the check of each call against its entry point's allow-list.
 *
 * checkCall runs first on each entry point. The Content Modifier "Parameters" before it sets the
 * exchange properties fcon.entryPoint ("read" or "write"), fcon.allowList (the entry point's
 * calls, "METHOD path" separated by ";"), fcon.version and fcon.sapClient. A call to "_info" is
 * answered here with the iFlow's version and allow-list. A call on the list is passed on to
 * SAP S/4HANA (fcon.route = "pass"); any other is answered 403. The caller's X-Correlation-Id
 * becomes the message's application id, so the call can be found in the message monitor.
 * markSap marks SAP's answers, refusals included; the iFlow's own answers are marked "cpi".
 */
import com.sap.gateway.ip.core.customdev.util.Message
import groovy.json.JsonOutput
import groovy.transform.Field

import java.util.regex.Pattern

// One key in parentheses after an entity set's path, such as ('FG-1001'): quoted texts (a quote
// in one doubled) and other characters, but no parenthesis, slash or stray quote.
@Field final String KEY = /\((?:'(?:[^']|'')*'|[^'()\/])*\)/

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
    return message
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
    return parts.length == 2 && method == parts[0] && path ==~ (Pattern.quote(parts[1]) + "(?:" + KEY + ")?")
}

String withClient(String query, String sapClient) {
    String client = "sap-client=" + URLEncoder.encode(sapClient, "UTF-8")
    return query ? query + "&" + client : client
}

Message answer(Message message, int status, String contentType, String body) {
    message.setHeader("CamelHttpResponseCode", status)
    message.setHeader("Content-Type", contentType)
    message.setHeader("X-Fcon-Source", "cpi")
    message.setProperty("fcon.route", "answered")
    message.setBody(body)
    return message
}
