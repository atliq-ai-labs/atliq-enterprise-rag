# Access control

API keys identify **services** (applications, ingestion jobs, operators), never end users. Access below the pipeline level
is expressed in document metadata and enforced by the filters of a trusted caller.

## Keys, roles and grants

Keys are defined in a key file (`API_KEYS_FILE`, default `/app/config/keys.yaml`):

```yaml
keys:
  - name: admin-bot
    key_sha256: "6e40d0cf754dd9d9871940b915744d069cdf27f606998aadb5e6c25132ad1265"   # the hex SHA-256 of the key
    role: admin
    pipelines: ["*"]
  - name: ingest-policies
    key: rag-ingest-key-0002          # plain keys are for development only: a warning is logged
    role: editor
    pipelines: ["policies"]
  - name: support-app
    key_sha256: "..."
    role: viewer
    pipelines: ["policies", "regulations"]
```

Names are unique and exactly one of `key` and `key_sha256` is given. Hashed keys are compared in constant time; produce
a digest with `printf '%s' "$KEY" | sha256sum`. The file is validated at start-up (the service refuses to start on an
error) and on reload. The legacy `API_KEYS` variable (`name:key` pairs separated by commas) adds admin keys with every
grant and is meant for development.

| Operation | viewer | editor | admin |
|---|---|---|---|
| `GET /health`, `/v1/version`, `/v1/me` | yes | yes | yes |
| List and get granted pipelines, documents and chunks | yes | yes | yes |
| `query`, `answer`, MCP `search` and `list_collections` | yes | yes | yes |
| Upload, delete and reindex documents | no | yes | yes |
| Create, list and delete sources; `sync`; list and get jobs | no | yes | yes |
| `PATCH` a pipeline's settings; delete a pipeline; export a pipeline | no | no | yes |
| Create a pipeline | no | no | yes, with the grant `*` |
| `GET /v1/queries`, `GET /v1/keys`, `POST /v1/keys/reload` | no | no | yes, with the grant `*` |

An operation outside the role's rights is `403 FORBIDDEN` with `details.required_role`.

A key sees and uses only the pipelines it is granted. A request that names an ungranted pipeline is
`404 COLLECTION_NOT_FOUND`, the same answer as for a missing one, so existence is not disclosed. Jobs and the query log
are limited to granted pipelines in the same way.

## Rotating keys

Keys exist only in the key file. To rotate one: add the new key, `POST /v1/keys/reload`, move the clients over, remove the
old key, reload again. A reload is atomic: an invalid file returns `422` and the current keys stay in place. Logs and the
query log record the key *name* and role, never the key.

## End-user access: metadata plus caller filters

The service does not authenticate end users and does not read identity tokens. Use this pattern:

1. **Label documents when you ingest them** with list-valued metadata naming who may see them:
   `{"allowed_roles": ["traveller", "support_agent"]}`. The key name is your choice. Documents everyone may read carry a
   role every caller adds, such as `public`.
2. **Filter on every call.** A trusted backend authenticates the user with its own identity provider, derives the user's
   roles, and sends every query with `{"allowed_roles": {"any_of": ["traveller", "public"]}}`.
3. **The backend holds the API key.** End users never receive it.

Because filters are applied inside the retrieval SQL, excluded chunks never reach ranking or the language model: a
document with `allowed_roles: ["support_agent"]` cannot appear in the excerpts of an answer to a caller that filtered
on `["traveller", "public"]`.

### Enforcing the filter with the SDK

```python
from atliq.agents import Principal
from atliq.rag import Client, MandatoryFilters, PipelineContext

rag = Client(base_url="https://rag.example.internal", api_key=os.environ["RAG_KEY"])
pipe = rag.pipeline("handbook")
pipe.hooks.pre_query.append(
    MandatoryFilters(lambda ctx: {"allowed_roles": {"any_of": [*ctx.principal.roles, "public"]}})
)
ctx = PipelineContext(principal=Principal("u7", roles=["staff"]))      # from your authentication layer
hits = await pipe.query("what is the salary band for level 4?", ctx=ctx)
```

`MandatoryFilters` merges the filter into every query and answer, refuses a call whose own filters try to override it, and
fails closed: if the function raises, the query never runs unfiltered.

## The explorer

The explorer (`/ui`) uses one account (`UI_USER`, `UI_PASSWORD`) and a signed session cookie. It acts as an `admin` key with
every grant. Change the default account before exposing the service.
