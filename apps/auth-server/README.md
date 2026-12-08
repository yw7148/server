# Auth Server production deployment

The production OIDC issuer is `https://auth.youngwon.me`.
Create its DNS record pointing to the production ingress and register
`https://auth.youngwon.me/login/oauth2/code/google` as a Google OAuth web-client redirect URI.

The public Docker Hub image is `yw7148/youngwon-auth-server`.

The OCI Vault supplies the following secret names through External Secrets Operator.

| Vault secret | Purpose |
| --- | --- |
| `auth-server-db-url` | JDBC TLS URL for the dedicated Auth Server schema |
| `auth-server-admin-google-sub` | Stable Google subject of the configured administrator, taken from the verified production account |
| `auth-server-db-user` | Dedicated Oracle schema user `AUTH_SERVER` |
| `auth-server-db-password` | Password for the dedicated Oracle schema user |
| `auth-server-admin-client-secret` | Portfolio administrator client secret |
| `auth-server-user-client-secret` | Portfolio user client secret |
| `auth-server-google-client-id` | Google OAuth web-client ID |
| `auth-server-google-client-secret` | Google OAuth web-client secret |
| `auth-server-signing-key-password` | Password for the PKCS#12 key store |
| `auth-server-signing-key-p12` | Base64-encoded PKCS#12 file, alias `auth-signing` |

Configure the matching client secrets, issuer, audience and separate session keys
in the portfolio Vercel project. Keep signing keys and Google credentials on the
Auth Server. The Auth Server runs one replica because its current authorization
and session state are in memory.

Provision `AUTH_SERVER` in the existing Autonomous Database using the Terraform repository before deploying the DB-backed Auth Server. Flyway creates the user and role tables on startup. The Auth Server grants the configured subject the `ADMIN` role on verified Google login. To remove the fixed assignment, update the Vault value and roll out the configuration before revoking the old DB role. The Oracle connection pool is limited to five connections with one idle connection to leave capacity for DB administration.

Before enabling the Gateway ingress switch, verify TLS and the issuer's
discovery and JWKS endpoints, then test the administrator and regular user
login flows.
