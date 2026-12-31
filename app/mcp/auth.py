"""OAuth 2.1 resource-server token verification for the MCP endpoint.

The authorization server is an external identity provider. This service
verifies its signed JWT access tokens using issuer metadata, JWKS, audience,
expiry, and scope claims; it does not mint or self-sign production tokens.
"""
import asyncio
import logging
from typing import Any

import jwt
from mcp.server.auth.provider import AccessToken, TokenVerifier

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


class JwksAccessTokenVerifier(TokenVerifier):
    """Verify signed access tokens issued for this exact MCP resource."""

    def __init__(self, settings: Settings | None = None, jwks_client: Any = None):
        self.settings = settings or get_settings()
        self.issuer = self.settings.mcp_auth_issuer_url
        self.audience = self.settings.mcp_resource_server_url
        jwks_url = self.settings.mcp_auth_jwks_url
        if not self.issuer or not self.audience or not jwks_url:
            raise RuntimeError(
                "MCP_AUTH_ISSUER_URL, MCP_RESOURCE_SERVER_URL, and MCP_AUTH_JWKS_URL "
                "must be configured before the MCP server starts."
            )

        self.algorithms = [
            item.strip()
            for item in self.settings.mcp_jwt_algorithms.split(",")
            if item.strip()
        ]
        if not self.algorithms or any(item.lower() == "none" for item in self.algorithms):
            raise ValueError("MCP_JWT_ALGORITHMS must contain explicit signing algorithms.")

        self._jwks_client = jwks_client or jwt.PyJWKClient(
            jwks_url,
            timeout=self.settings.mcp_jwks_timeout_seconds,
            cache_jwk_set=True,
            cache_keys=True,
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        """Return verified identity/scope information, or None for an invalid token."""
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in self.algorithms:
                return None

            signing_key = await asyncio.to_thread(
                self._jwks_client.get_signing_key_from_jwt,
                token,
            )
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=self.algorithms,
                issuer=self.issuer,
                audience=self.audience,
                leeway=30,
                options={"require": ["iss", "aud", "exp", "sub"]},
            )
        except jwt.PyJWKClientConnectionError:
            # The TokenVerifier protocol has no transient-error channel; fail closed.
            logger.warning("MCP token verification unavailable because the JWKS endpoint could not be reached.")
            return None
        except jwt.PyJWKClientError:
            logger.warning("MCP token verification failed while resolving the signing key.")
            return None
        except (jwt.PyJWTError, KeyError, TypeError, ValueError):
            return None

        raw_scopes = claims.get("scope", claims.get("scp", []))
        if isinstance(raw_scopes, str):
            scopes = raw_scopes.split()
        elif isinstance(raw_scopes, list) and all(isinstance(scope, str) for scope in raw_scopes):
            scopes = raw_scopes
        else:
            return None

        client_id = claims.get("client_id") or claims.get("azp") or claims.get("appid")
        subject = claims.get("sub")
        if not isinstance(client_id, str) or not client_id or not isinstance(subject, str) or not subject:
            return None

        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=scopes,
            expires_at=int(claims["exp"]),
            resource=self.audience,
            subject=subject,
            claims={"iss": claims.get("iss")},
        )
