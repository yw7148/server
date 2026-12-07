# Auth Server production deployment

The production OIDC issuer is `https://auth.youngwon.me`.
Create its DNS record pointing to the production ingress and register
`https://auth.youngwon.me/login/oauth2/code/google` as a Google OAuth web-client redirect URI.

The OCI Vault supplies the following secret names through External Secrets Operator.

| Vault secret | Purpose |
| --- | --- |
| `auth-server-db-url` | JDBC TLS URL for the dedicated Auth Server schema |
| `auth-server-db-user` | Dedicated Oracle schema user `AUTH_SERVER` |
| `auth-server-db-password` | Password for the dedicated Oracle schema user |
| `auth-server-admin-client-secret` | Portfolio administrator client secret |
| `auth-server-user-client-secret` | Portfolio user client secret |
| `auth-server-google-client-id` | Google OAuth web-client ID |
| `auth-server-google-client-secret` | Google OAuth web-client secret |
| `auth-server-signing-key-password` | Password for the PKCS#12 key store |
| `auth-server-signing-key-p12` | Base64-encoded PKCS#12 file, alias `auth-signing` |
| `youngwon-ghcr-dockerconfigjson` | Docker config JSON for a credential with read access to the private GHCR images |

Configure the matching client secrets, issuer, audience and separate session keys
in the portfolio Vercel project. Keep signing keys and Google credentials on the
Auth Server. The Auth Server runs one replica because its current authorization
and session state are in memory.

Provision `AUTH_SERVER` in the existing Autonomous Database using the Terraform repository before deploying Auth Server 0.0.2. Flyway creates the user and role tables on startup. After the first Google login, a database administrator assigns the initial `ADMIN` role to the verified Google subject.

Before enabling the Gateway ingress switch, verify TLS and the issuer's
discovery and JWKS endpoints, then test the administrator and regular user
login flows.
