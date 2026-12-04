import feature_flags


def checkout(request):
    if feature_flags.enabled("new_checkout"):
        return express_checkout(request)
    return legacy_checkout(request)


def show_tracking():
    return feature_flags.enabled("shipment_tracking")
