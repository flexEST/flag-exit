import feature_flags


def checkout(request):
    if feature_flags.enabled("new_checkout"):
        return express_checkout(request)
    return legacy_checkout(request)


def evaluate_experiment(flag_name):
    return feature_flags.enabled(flag_name)
