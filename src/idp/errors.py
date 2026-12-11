class IdpError(Exception):
    pass


class ConfigError(IdpError):
    pass


class ProviderError(IdpError):
    pass


class TransientProviderError(ProviderError):
    pass


class ResponseFormatError(ProviderError):
    pass
