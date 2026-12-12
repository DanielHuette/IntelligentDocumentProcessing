class BelegerfassungError(Exception):
    pass


class ConfigError(BelegerfassungError):
    pass


class ProviderError(BelegerfassungError):
    pass


class TransientProviderError(ProviderError):
    pass


class ResponseFormatError(ProviderError):
    pass
