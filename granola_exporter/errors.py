"""Erreurs affichées telles quelles à l'utilisateur."""


class ExporterError(Exception):
    """Erreur attendue, avec un message clair."""


class ConfigError(ExporterError):
    """Configuration absente ou invalide."""


class DestinationError(ExporterError):
    """Dossier de destination absent ou inaccessible."""


class LoginRequired(ExporterError):
    """L'utilisateur doit se reconnecter à Granola."""


class SourceError(ExporterError):
    """Granola est injoignable ou sa réponse est illisible."""


class RateLimited(SourceError):
    """Granola refuse temporairement les requêtes."""
