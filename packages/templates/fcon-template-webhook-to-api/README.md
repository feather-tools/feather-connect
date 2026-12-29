# fcon-template-webhook-to-api

Feather Connect's template *Webhook to API*: a complete project in which a system tells the hub, by a signed webhook, that a record changed;
the hub fetches the record from the system's JSON web API and writes it to a second API. It uses only
the built-in connector for JSON web APIs; its example fetches the simulated ERP 1's materials and sets
them as POS 1's items. Start a project from it in an empty folder:

```
fcon new --template webhook-to-api
```

The copy is yours: it names its folder's package, and a later version of this template never
changes it. Its own README is the guide, from the first run to a worker on a server.

The template is found through the entry point group `fcon.templates`; the project is the folder
`project/` of the module `fcon_template_webhook_to_api`.
