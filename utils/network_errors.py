"""Recognizable TLS failure without unsafe retry modes."""

def certificate_error(exc):
    seen=set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if any(word in str(exc).lower() for word in ('certificate verify failed','certificate_verify_failed','sslcertverificationerror','certificate verification','ssl:','tls certificate','certificateerror')):
            return True
        exc=exc.__cause__ or exc.__context__
    return False


def describe_network_error(exc):
    if certificate_error(exc):
        return 'Ошибка проверки TLS-сертификата. Проверьте системное время и доверенные сертификаты'
    return str(exc)


def raise_if_certificate_error(exc):
    if certificate_error(exc):
        raise RuntimeError(describe_network_error(exc)) from exc
