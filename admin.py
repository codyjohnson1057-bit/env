import config


def is_staff(uid: int) -> bool:
    return uid == config.OWNER_ID or uid in config.STAFF_IDS


def is_admin(db, uid: int) -> bool:
    return is_staff(uid) or db.is_admin(uid)


def bypass_limits(db, uid: int) -> bool:
    return is_admin(db, uid)


def dm_allowed(db, uid: int) -> bool:
    return is_admin(db, uid)


def limits_for(db, uid: int) -> dict:
    lim = dict(config.LIMITS)
    if bypass_limits(db, uid):
        lim.update({
            "max_wallets": 9999,
            "max_multisplit": 9999,
            "min_cut": 0.0,
            "max_cut": 100.0,
            "min_vanity_len": 1,
            "max_vanity_len": 64,
            "max_notification_rules": 9999,
            "max_topups_list": 9999,
        })
    return lim