"""
Access to the LDAP directory: connection, user search and the conversion of
directory entries into the dicts the person sync understands.
"""

import re
import ssl
import weakref

import ldap3
from flask import current_app
from ldap3.utils.conv import escape_filter_chars
from ldap3.utils.dn import to_dn
from sqlalchemy.sql.expression import not_

from zou.app import config
from zou.app.exceptions import (
    InactiveUserException,
    IsUserLimitReachedException,
    LdapAccountConflictException,
    LdapAmbiguousGroupException,
    LdapAmbiguousUserException,
    LdapConfigurationException,
    LdapGroupNotFoundException,
    LdapUnreadableGroupException,
    PersonNotFoundException,
    WrongPasswordException,
)
from zou.app.models.person import Person
from zou.app.services import persons_service

# Patched to ldap3.MOCK_SYNC in tests.
CLIENT_STRATEGY = ldap3.SYNC

# Active Directory returns at most 1000 entries for each search: read the
# entries page by page, below that limit.
SEARCH_PAGE_SIZE = 500
PAGED_RESULTS_CONTROL = "1.2.840.113556.1.4.319"
# Servers a search goes through at most, from referral to referral.
MAX_REFERRALS = 5
IN_CHAIN_RULE = "1.2.840.113556.1.4.1941"
# Role given by each role group setting, the highest role first: a user in
# several role groups gets the first one. A user in none gets "user".
ROLE_GROUPS = [
    ("admin", "LDAP_ADMIN_GROUP"),
    ("manager", "LDAP_MANAGER_GROUP"),
    ("supervisor", "LDAP_SUPERVISOR_GROUP"),
    ("client", "LDAP_CLIENT_GROUP"),
    ("vendor", "LDAP_VENDOR_GROUP"),
]
# An attribute name (letters, digits, hyphens) or an OID.
ATTRIBUTE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*|[0-9]+(\.[0-9]+)+")
# Groups read by read_groups, for each open connection.
GROUPS_BY_CONNECTION = weakref.WeakKeyDictionary()


def get_settings():
    """
    The directory connection settings, from the configuration.
    """
    keys = [
        "LDAP_HOST",
        "LDAP_PORT",
        "LDAP_PASSWORD",
        "LDAP_BASE_DN",
        "LDAP_DOMAIN",
        "LDAP_USER",
        "LDAP_GROUP",
        "LDAP_SSL",
        "EMAIL_DOMAIN",
        "LDAP_EXCLUDED_ACCOUNTS",
        "LDAP_IS_AD",
        "LDAP_IS_AD_SIMPLE",
        "LDAP_SEARCH_BIND",
        "LDAP_USER_FILTER",
        "LDAP_VERIFY_CERTIFICATES",
        "LDAP_CA_FILE",
        "LDAP_NESTED_GROUPS",
        "LDAP_START_TLS",
        "LDAP_LOGIN_ATTRIBUTE",
        "LDAP_FIRST_NAME_ATTRIBUTE",
        "LDAP_LAST_NAME_ATTRIBUTE",
        "LDAP_EMAIL_ATTRIBUTE",
        "LDAP_THUMBNAIL_ATTRIBUTE",
        "LDAP_IMPORT_THUMBNAIL",
        "LDAP_ADMIN_GROUP",
        "LDAP_MANAGER_GROUP",
        "LDAP_SUPERVISOR_GROUP",
        "LDAP_CLIENT_GROUP",
        "LDAP_VENDOR_GROUP",
        "LDAP_CONNECT_TIMEOUT",
        "LDAP_TIMEOUT",
        "LDAP_FOLLOW_REFERRALS",
        "LDAP_ALLOWED_REFERRAL_HOSTS",
    ]
    return {key: current_app.config[key] for key in keys}


def is_ad(settings):
    """
    Whether the directory is an Active Directory.
    """
    return bool(settings["LDAP_IS_AD"] or settings["LDAP_IS_AD_SIMPLE"])


def get_attribute_name(settings, key, default):
    """
    Name of the entry attribute set by the given setting, else the default.
    The names go into the search filters, so anything but an attribute name
    or an OID is refused.
    """
    attribute = settings[key].strip()
    if not attribute:
        return default
    if not ATTRIBUTE_NAME.fullmatch(attribute):
        raise LdapConfigurationException(f"Invalid {key}: {attribute}")
    return attribute


def get_login_attribute(settings):
    """
    Name of the entry attribute holding the desktop login: the configured
    one, else the usual one of the directory type.
    """
    if settings["LDAP_IS_AD_SIMPLE"]:
        default = "cn"
    elif settings["LDAP_IS_AD"]:
        default = "sAMAccountName"
    else:
        default = "uid"
    return get_attribute_name(settings, "LDAP_LOGIN_ATTRIBUTE", default)


def get_mapped_attributes(settings):
    """
    Names of the entry attributes holding the first name, the last name, the
    emails and the photo of a user.
    """
    return {
        "first_name": get_attribute_name(
            settings, "LDAP_FIRST_NAME_ATTRIBUTE", "givenName"
        ),
        "last_name": get_attribute_name(
            settings, "LDAP_LAST_NAME_ATTRIBUTE", "sn"
        ),
        "email": get_attribute_name(settings, "LDAP_EMAIL_ATTRIBUTE", "mail"),
        "thumbnail": get_attribute_name(
            settings,
            "LDAP_THUMBNAIL_ATTRIBUTE",
            "thumbnailPhoto" if is_ad(settings) else "jpegPhoto",
        ),
    }


def get_tls(settings):
    """
    TLS settings of the directory connection. Without certificate
    verification, ldap3 accepts any server certificate. The host name is
    sent (SNI) for the servers that pick their certificate from it.
    """
    if not settings["LDAP_VERIFY_CERTIFICATES"]:
        return None
    return ldap3.Tls(
        validate=ssl.CERT_REQUIRED,
        ca_certs_file=settings["LDAP_CA_FILE"] or None,
        sni=settings["LDAP_HOST"],
    )


def get_allowed_referral_hosts(settings):
    """
    Hosts a referral may send the connection to, with the same credentials:
    the directory host and the ones of LDAP_ALLOWED_REFERRAL_HOSTS. ldap3
    compares the host names as they are written, without any resolution.
    """
    hosts = [settings["LDAP_HOST"]]
    for host in settings["LDAP_ALLOWED_REFERRAL_HOSTS"].split(","):
        host = host.strip()
        if host and host not in hosts:
            hosts.append(host)
    return [(host, True) for host in hosts]


def get_server(settings, get_info=ldap3.ALL):
    """
    The directory server described by the settings. Reading its info (schema
    included) costs requests: ask for it only when it is needed.
    """
    return ldap3.Server(
        f"{settings['LDAP_HOST']}:{settings['LDAP_PORT']}",
        get_info=get_info,
        use_ssl=settings["LDAP_SSL"],
        tls=get_tls(settings),
        connect_timeout=settings["LDAP_CONNECT_TIMEOUT"],
        allowed_referral_hosts=get_allowed_referral_hosts(settings),
    )


def connect(settings, user, password, authentication, get_info=ldap3.ALL):
    """
    Open a connection to the directory and bind it with the given identity.
    With StartTLS, the connection is encrypted before the bind, and a
    failed StartTLS raises before any password is sent. ldap3 does not
    follow the referrals: search_directory does.
    """
    auto_bind = True
    if settings["LDAP_START_TLS"]:
        if settings["LDAP_SSL"]:
            raise LdapConfigurationException(
                "LDAP_SSL and LDAP_START_TLS cannot be both set"
            )
        auto_bind = ldap3.AUTO_BIND_TLS_BEFORE_BIND
    conn = ldap3.Connection(
        get_server(settings, get_info=get_info),
        user=user,
        password=password,
        authentication=authentication,
        raise_exceptions=True,
        auto_bind=auto_bind,
        # 0 would make the socket non-blocking: it means no timeout.
        receive_timeout=settings["LDAP_TIMEOUT"] or None,
        auto_referrals=False,
        client_strategy=CLIENT_STRATEGY,
    )
    if not conn.bound:
        # The mock strategies skip auto_bind.
        conn.bind()
    return conn


def open_service_connection(settings):
    """
    Bind to the directory with the configured service account. Refuse an
    empty password: some directories take it as an anonymous bind.
    """
    if not settings["LDAP_PASSWORD"]:
        raise LdapConfigurationException("LDAP_PASSWORD is not set")
    if settings["LDAP_IS_AD_SIMPLE"]:
        user = settings["LDAP_USER"]
        authentication = ldap3.SIMPLE
    elif settings["LDAP_IS_AD"]:
        user = f"{settings['LDAP_DOMAIN']}\\{settings['LDAP_USER']}"
        authentication = ldap3.NTLM
    elif "=" in settings["LDAP_USER"]:
        # LDAP_USER is already a full bind DN, use it as is. OpenLDAP
        # admin accounts often live outside the users base DN
        # (e.g. cn=admin,dc=studio,dc=local).
        user = settings["LDAP_USER"]
        authentication = ldap3.SIMPLE
    else:
        user = f"uid={settings['LDAP_USER']},{settings['LDAP_BASE_DN']}"
        authentication = ldap3.SIMPLE
    return connect(settings, user, settings["LDAP_PASSWORD"], authentication)


def build_member_of_filter(settings, group):
    """
    Active Directory filter matching the members of the given group DN, and
    of its subgroups with LDAP_NESTED_GROUPS.
    """
    group = escape_filter_chars(compact_dn(group))
    if settings["LDAP_NESTED_GROUPS"]:
        # LDAP_MATCHING_RULE_IN_CHAIN: members of the subgroups too.
        return f"(memberOf:{IN_CHAIN_RULE}:={group})"
    return f"(memberOf={group})"


def build_person_filter(settings, identity_filter=""):
    """
    Filter matching the person entries (restricted to the configured group on
    Active Directory), optionally narrowed by an identity filter. A
    configured user filter replaces the default object class filter.
    """
    user_filter = settings["LDAP_USER_FILTER"].strip()
    if user_filter:
        if not user_filter.startswith("("):
            user_filter = f"({user_filter})"
        parts = [user_filter]
    elif is_ad(settings):
        parts = ["(objectClass=person)", "(!(objectClass=computer))"]
    else:
        parts = ["(objectClass=person)"]
    if is_ad(settings):
        if len(settings["LDAP_GROUP"]) > 0:
            parts.append(
                build_member_of_filter(settings, settings["LDAP_GROUP"])
            )
    if identity_filter:
        parts.append(identity_filter)
    return f"(&{''.join(parts)})"


def get_user_attributes(settings):
    """
    Attributes to read on the user entries. The photo is left out when it is
    not imported.
    """
    attributes = ["cn"]
    if is_ad(settings):
        if not settings["LDAP_IS_AD_SIMPLE"]:
            attributes += ["sAMAccountName"]
        attributes += ["userAccountControl", "objectGUID"]
    else:
        attributes += ["uid", "uniqueIdentifier", "organizationalStatus"]
    mapped = get_mapped_attributes(settings)
    if not settings["LDAP_IMPORT_THUMBNAIL"]:
        del mapped["thumbnail"]
    for attribute in [get_login_attribute(settings), *mapped.values()]:
        if attribute not in attributes:
            attributes.append(attribute)
    return attributes


def clean_value(value):
    """
    String form of an attribute value, empty for an empty attribute.
    """
    cleaned_value = str(value)
    if cleaned_value == "[]":
        cleaned_value = ""
    return cleaned_value


def compact_dn(dn):
    """
    DN without the spaces around its parts, the form ldap3 accepts as a
    search base. Case is kept: the directory reads it.
    """
    return ",".join(part.strip() for part in to_dn(dn))


def normalize_dn(dn):
    """
    Canonical form of a DN, to compare DNs regardless of case and spacing.
    """
    return ",".join(part.strip().lower() for part in to_dn(dn))


def is_excluded(settings, desktop_login):
    """
    Whether the login is in the list of accounts to leave out.
    """
    excluded = [
        account.strip()
        for account in settings["LDAP_EXCLUDED_ACCOUNTS"].split(",")
        if account.strip()
    ]
    return desktop_login in excluded


def get_desktop_login(entry, settings):
    """
    Desktop login of a directory entry.
    """
    return clean_value(getattr(entry, get_login_attribute(settings)))


def get_missing_attribute(entry, settings):
    """
    Name of the attribute without which an entry is not a user account, or
    None when the entry has it: the login, and on Active Directory the
    account flags (a contact has none).
    """
    if not get_desktop_login(entry, settings):
        return get_login_attribute(settings)
    if is_ad(settings) and entry.userAccountControl.value is None:
        return "userAccountControl"
    return None


def get_ldap_uid(entry, settings):
    """
    Unique identifier of a directory entry, or None.
    """
    if is_ad(settings):
        return clean_value(entry.objectGUID)
    if entry.uniqueIdentifier:
        return clean_value(entry.uniqueIdentifier)
    return None


def entry_to_user(entry, settings):
    """
    Convert a directory entry into a dict the person sync understands.
    """
    ad = is_ad(settings)
    mapped = get_mapped_attributes(settings)
    desktop_login = get_desktop_login(entry, settings)
    thumbnail = None
    if settings["LDAP_IMPORT_THUMBNAIL"]:
        thumbnails = getattr(entry, mapped["thumbnail"]).raw_values
        if len(thumbnails) > 0 and len(thumbnails[0]) > 0:
            thumbnail = thumbnails[0]

    emails = getattr(entry, mapped["email"]).values
    if len(emails) == 0:
        emails = [f"{desktop_login}@{settings['EMAIL_DOMAIN']}"]
    else:

        def sort_mails(email):
            if email == desktop_login:
                return -2
            elif settings["EMAIL_DOMAIN"] in email:
                return -1
            else:
                return 0

        emails = sorted(emails, key=sort_mails)

    if ad:
        active = bool(entry.userAccountControl.value & 2) is False
    elif entry.organizationalStatus:
        active = entry.organizationalStatus.value.lower() == "active"
    else:
        active = False

    return {
        "first_name": clean_value(
            getattr(entry, mapped["first_name"]) or entry.cn
        ),
        "last_name": clean_value(getattr(entry, mapped["last_name"])),
        "email": emails[0].lower(),
        "emails": emails,
        "desktop_login": desktop_login,
        "thumbnail": thumbnail,
        "active": active,
        "ldap_uid": get_ldap_uid(entry, settings),
    }


def is_dn(group):
    """
    Whether a configured group is written as a DN rather than as a name.
    """
    return "=" in group


def get_group_member_dns(conn, settings, group=None):
    """
    Normalized DNs of the members of the given group, by default the
    configured group (OpenLDAP only). The group is a DN or a name; several
    groups with the same name are refused, not picked at random. None when
    no group is configured.
    """
    if group is None:
        group = settings["LDAP_GROUP"]
    if len(group) == 0:
        return None
    if settings["LDAP_NESTED_GROUPS"]:
        return get_nested_group_member_dns(conn, settings, group)
    if is_dn(group):
        try:
            entries = search_directory(
                conn,
                settings,
                compact_dn(group),
                "(objectClass=groupOfUniqueNames)",
                ["uniqueMember"],
                scope=ldap3.BASE,
            )
        except (
            ldap3.core.exceptions.LDAPNoSuchObjectResult,
            ldap3.core.exceptions.LDAPInvalidDNSyntaxResult,
            ldap3.core.exceptions.LDAPInvalidDnError,
        ):
            raise LdapGroupNotFoundException(f"LDAP group not found: {group}")
    else:
        escaped = escape_filter_chars(group)
        entries = search_directory(
            conn,
            settings,
            settings["LDAP_BASE_DN"],
            f"(&(objectClass=groupOfUniqueNames)(cn={escaped}))",
            ["uniqueMember"],
        )
    if len(entries) == 0:
        raise LdapGroupNotFoundException(f"LDAP group not found: {group}")
    if len(entries) > 1:
        raise_ambiguous_group(group, [entry.entry_dn for entry in entries])
    members = {normalize_dn(dn) for dn in entries[0].uniqueMember.values}
    check_members_are_readable(entries[0].entry_dn, members)
    return members


def check_members_are_readable(group_dn, members):
    """
    Refuse an OpenLDAP group without any member: uniqueMember is mandatory
    in a groupOfUniqueNames, so the connection cannot read it. Taken for an
    empty group, it would deactivate its members or reset their role.
    """
    if len(members) == 0:
        raise LdapUnreadableGroupException(
            f"No readable uniqueMember in LDAP group {group_dn}"
        )


def raise_ambiguous_group(group, dns):
    """
    Refuse a group name shared by several groups: whoever can create a
    group under the base DN could otherwise choose who gets its role.
    """
    raise LdapAmbiguousGroupException(
        f"Several LDAP groups are named {group}: {'; '.join(dns)}. "
        "Set the group DN instead."
    )


def get_nested_group_member_dns(conn, settings, group):
    """
    Normalized DNs of the members of the given group (a DN or a name) and
    of its subgroups, at any depth (OpenLDAP only). The groups are read once
    for each connection (read_groups), then expanded in memory.
    """
    groups = read_groups(conn, settings)
    if is_dn(group):
        wanted_dn = normalize_dn(group)
        roots = [groups[wanted_dn]["dn"]] if wanted_dn in groups else []
    else:
        roots = [
            details["dn"]
            for details in groups.values()
            if group.lower() in details["names"]
        ]
    if len(roots) == 0:
        raise LdapGroupNotFoundException(f"LDAP group not found: {group}")
    if len(roots) > 1:
        raise_ambiguous_group(group, roots)
    root = normalize_dn(roots[0])
    members = set()
    seen_groups = {root}
    to_expand = [root]
    while to_expand:
        group_details = groups[to_expand.pop()]
        check_members_are_readable(
            group_details["dn"], group_details["members"]
        )
        for member in group_details["members"]:
            if member in groups:
                if member not in seen_groups:
                    seen_groups.add(member)
                    to_expand.append(member)
            else:
                members.add(member)
    return members


def read_groups(conn, settings):
    """
    Every groupOfUniqueNames entry under the base DN, read in one search and
    kept for the life of the connection: a login or a sync reads them once,
    whatever the number of configured groups. Return a dict that maps the
    normalized DN of each group to its entry DN, its lowercased names and
    the normalized DNs of its members.
    """
    if conn not in GROUPS_BY_CONNECTION:
        GROUPS_BY_CONNECTION[conn] = {
            normalize_dn(entry.entry_dn): {
                "dn": entry.entry_dn,
                "names": [name.lower() for name in entry.cn.values],
                "members": [
                    normalize_dn(member)
                    for member in entry.uniqueMember.values
                ],
            }
            for entry in search_directory(
                conn,
                settings,
                settings["LDAP_BASE_DN"],
                "(objectClass=groupOfUniqueNames)",
                ["cn", "uniqueMember"],
                paged=True,
            )
        }
    return GROUPS_BY_CONNECTION[conn]


def search_directory(
    conn,
    settings,
    base_dn,
    search_filter,
    attributes,
    scope=ldap3.SUBTREE,
    paged=False,
    followed_referrals=0,
):
    """
    Entries of a search. Paged, it is read page by page, so that the server
    size limit does not cut the result: a server without paging support
    returns everything in the first page.

    Raise when the result is not complete. ldap3 does not for a search cut
    by a size or time limit, nor for a referral that is not followed, and
    the missing entries would pass for users gone from the directory.
    """
    entries = []
    cookie = None
    while True:
        conn.search(
            base_dn,
            search_filter,
            search_scope=scope,
            attributes=attributes,
            paged_size=SEARCH_PAGE_SIZE if paged else None,
            paged_cookie=cookie,
        )
        result = conn.result
        if result["result"] == ldap3.core.results.RESULT_REFERRAL:
            referral = None
            if followed_referrals < MAX_REFERRALS:
                referral = pick_referral(conn, settings, result["referrals"])
            if referral is not None:
                # The whole search starts again there: a page cookie is
                # only good for the server and the connection it comes from.
                referred_settings = get_referred_settings(settings, referral)
                referred_conn = connect(
                    referred_settings,
                    conn.user,
                    conn.password,
                    conn.authentication,
                    get_info=conn.server.get_info,
                )
                try:
                    return search_directory(
                        referred_conn,
                        referred_settings,
                        referral["base"] or base_dn,
                        referral["filter"] or search_filter,
                        attributes,
                        scope=referral["scope"] or scope,
                        paged=paged,
                        followed_referrals=followed_referrals + 1,
                    )
                finally:
                    referred_conn.unbind()
        if result["result"] != ldap3.core.results.RESULT_SUCCESS:
            raise ldap3.core.exceptions.LDAPOperationResult(
                result=result["result"],
                description=result["description"],
                dn=result["dn"],
                message=result["message"],
                response_type=result["type"],
            )
        entries.extend(conn.entries)
        cookie = (
            result.get("controls", {})
            .get(PAGED_RESULTS_CONTROL, {})
            .get("value", {})
            .get("cookie")
        )
        if not cookie:
            return entries


def pick_referral(conn, settings, referrals):
    """
    First referral the search may follow, the encrypted ones first, or None.
    The host must be allowed. The credentials are never sent in clear when
    the directory connection is encrypted: from LDAPS, only LDAPS.
    """
    if not settings["LDAP_FOLLOW_REFERRALS"]:
        return None
    allowed = [
        referral
        for referral in conn.strategy.valid_referral_list(referrals or [])
        if referral["ssl"] or not settings["LDAP_SSL"]
    ]
    allowed.sort(key=lambda referral: not referral["ssl"])
    return allowed[0] if allowed else None


def get_referred_settings(settings, referral):
    """
    Settings of the connection to the server of a referral: the ones of the
    directory, certificate check included, for another host. A plain
    connection keeps StartTLS when it is set.
    """
    allowed_hosts = [host for host, _ in get_allowed_referral_hosts(settings)]
    return {
        **settings,
        "LDAP_HOST": referral["host"],
        "LDAP_PORT": referral["port"] or settings["LDAP_PORT"],
        "LDAP_SSL": referral["ssl"],
        "LDAP_START_TLS": settings["LDAP_START_TLS"] and not referral["ssl"],
        "LDAP_ALLOWED_REFERRAL_HOSTS": ",".join(allowed_hosts),
    }


def search_users(conn, settings, skipped_entries=None):
    """
    Read the user entries of the directory (or of the configured group) and
    return them as dicts the person sync understands. Raise when the
    configured group is missing: an empty result would make the sync
    deactivate every LDAP person.

    An entry without its login or account flags is skipped. It is added to
    the skipped_entries list, when given, unless its status marks it
    inactive: its person has not left the directory.
    """
    group_members = None
    if is_ad(settings):
        check_group_exists(conn, settings)
    else:
        group_members = get_group_member_dns(conn, settings)
    role_members = get_role_member_dns(conn, settings)
    users = []
    for entry in search_directory(
        conn,
        settings,
        settings["LDAP_BASE_DN"],
        build_person_filter(settings),
        get_user_attributes(settings),
        paged=True,
    ):
        if is_excluded(settings, get_desktop_login(entry, settings)):
            continue
        if (
            group_members is not None
            and normalize_dn(entry.entry_dn) not in group_members
        ):
            continue
        missing_attribute = get_missing_attribute(entry, settings)
        if missing_attribute is not None:
            current_app.logger.warning(
                f"LDAP entry {entry.entry_dn} skipped: no "
                f"{missing_attribute} attribute."
            )
            if skipped_entries is not None and not is_explicitly_inactive(
                entry, settings
            ):
                skipped_entries.append(
                    describe_skipped_entry(entry, settings, missing_attribute)
                )
            continue
        user = entry_to_user(entry, settings)
        if role_members is not None:
            user["role"] = get_role(entry.entry_dn, role_members)
        users.append(user)
    return users


def describe_skipped_entry(entry, settings, missing_attribute):
    """
    What identifies the person of an entry that the sync skips.
    """
    email_attribute = get_mapped_attributes(settings)["email"]
    return {
        "dn": entry.entry_dn,
        "missing_attribute": missing_attribute,
        "ldap_uid": get_ldap_uid(entry, settings),
        "desktop_login": get_desktop_login(entry, settings),
        "emails": [
            str(email).lower()
            for email in getattr(entry, email_attribute).values
        ],
    }


def find_skipped_entry(person, skipped_entries):
    """
    Return the skipped entry of the given person or None. The directory uid
    decides when both have one. Otherwise, the desktop login or an email
    is enough.
    """
    for entry in skipped_entries:
        if entry["ldap_uid"] and person["ldap_uid"]:
            if entry["ldap_uid"] == person["ldap_uid"]:
                return entry
        elif (
            entry["desktop_login"]
            and entry["desktop_login"] == person["desktop_login"]
        ) or (person["email"] or "").lower() in entry["emails"]:
            return entry
    return None


def check_group_exists(conn, settings, group=None):
    """
    Raise when the given group, by default the configured group, is not in
    the directory. Nothing to check when no group is configured.
    """
    if group is None:
        group = settings["LDAP_GROUP"]
    if len(group) == 0:
        return
    if is_ad(settings):
        try:
            entries = search_directory(
                conn,
                settings,
                compact_dn(group),
                "(objectClass=group)",
                ldap3.NO_ATTRIBUTES,
                scope=ldap3.BASE,
            )
        except (
            ldap3.core.exceptions.LDAPNoSuchObjectResult,
            ldap3.core.exceptions.LDAPInvalidDNSyntaxResult,
            ldap3.core.exceptions.LDAPInvalidDnError,
        ):
            raise LdapGroupNotFoundException(f"LDAP group not found: {group}")
        if len(entries) == 0:
            raise LdapGroupNotFoundException(f"LDAP group not found: {group}")
    else:
        get_group_member_dns(conn, settings, group)


def get_role_groups(settings):
    """
    Configured role groups, as (role, group) pairs, the highest role first.
    """
    return [
        (role, settings[key].strip())
        for role, key in ROLE_GROUPS
        if settings[key].strip()
    ]


def get_role_member_dns(conn, settings):
    """
    Normalized DNs of the members of each configured role group, as
    (role, DNs) pairs, the highest role first. None when no role group is
    configured. Raise when a role group is missing: its members would lose
    their role.
    """
    role_groups = get_role_groups(settings)
    if len(role_groups) == 0:
        return None
    role_members = []
    for role, group in role_groups:
        if is_ad(settings):
            check_group_exists(conn, settings, group)
            members = {
                normalize_dn(entry.entry_dn)
                for entry in search_directory(
                    conn,
                    settings,
                    settings["LDAP_BASE_DN"],
                    build_member_of_filter(settings, group),
                    ldap3.NO_ATTRIBUTES,
                    paged=True,
                )
            }
        else:
            members = get_group_member_dns(conn, settings, group)
        role_members.append((role, members))
    return role_members


def get_role(entry_dn, role_members):
    """
    Role of the entry with given DN: the one of its highest role group, else
    "user".
    """
    dn = normalize_dn(entry_dn)
    for role, members in role_members:
        if dn in members:
            return role
    return "user"


def get_entry_role(conn, settings, entry):
    """
    Role of a single directory entry, read from the role groups. None when
    no role group is configured. Raise when a role group is missing.
    """
    role_groups = get_role_groups(settings)
    if len(role_groups) == 0:
        return None
    for role, group in role_groups:
        if is_ad(settings):
            check_group_exists(conn, settings, group)
            if search_directory(
                conn,
                settings,
                entry.entry_dn,
                build_member_of_filter(settings, group),
                ldap3.NO_ATTRIBUTES,
                scope=ldap3.BASE,
            ):
                return role
        elif normalize_dn(entry.entry_dn) in get_group_member_dns(
            conn, settings, group
        ):
            return role
    return "user"


def build_identity_filter(settings, identifier, ldap_uid=None):
    """
    Filter matching the entry of the given identifier (login or email), or of
    the given directory unique id.
    """
    escaped = escape_filter_chars(identifier)
    if ldap_uid is not None:
        escaped_uid = escape_filter_chars(ldap_uid)
        if is_ad(settings):
            return f"(objectGUID={escaped_uid})"
        return f"(uniqueIdentifier={escaped_uid})"
    if "@" in identifier:
        email = get_mapped_attributes(settings)["email"]
        if is_ad(settings):
            return f"(|({email}={escaped})(userPrincipalName={escaped}))"
        return f"({email}={escaped})"
    return f"({get_login_attribute(settings)}={escaped})"


def search_entries(conn, settings, identity_filter, group_members=None):
    """
    Entries matching the identity filter anywhere under the base DN. When
    group members are given (normalized DNs), keep only their entries.
    """
    entries = search_directory(
        conn,
        settings,
        settings["LDAP_BASE_DN"],
        build_person_filter(settings, identity_filter),
        get_user_attributes(settings),
    )
    if group_members is not None:
        entries = [
            entry
            for entry in entries
            if normalize_dn(entry.entry_dn) in group_members
        ]
    return entries


def find_user_entry(
    conn, settings, identifier, ldap_uid=None, desktop_login=None
):
    """
    Find the directory entry of a user anywhere under the base DN, by its
    directory unique id first, then by the desktop login of the known
    person, then by the typed login or email. Return None when none of
    them matches.
    """
    group_members = None
    if is_ad(settings):
        check_group_exists(conn, settings)
    else:
        group_members = get_group_member_dns(conn, settings)
    identity_filters = []
    if ldap_uid:
        identity_filters.append(
            build_identity_filter(settings, identifier, ldap_uid)
        )
    if desktop_login:
        login = escape_filter_chars(desktop_login)
        identity_filters.append(f"({get_login_attribute(settings)}={login})")
    identity_filters.append(build_identity_filter(settings, identifier))
    entries = []
    for identity_filter in identity_filters:
        entries = search_entries(
            conn, settings, identity_filter, group_members
        )
        if len(entries) > 0:
            break
    if len(entries) == 0:
        return None
    if len(entries) > 1:
        raise LdapAmbiguousUserException(
            f"Several LDAP entries match: {identifier}"
        )
    return entries[0]


def check_user_password(settings, entry, password):
    """
    Check the password of a directory entry by binding with it.
    """
    if is_ad(settings) and not settings["LDAP_IS_AD_SIMPLE"]:
        user = f"{settings['LDAP_DOMAIN']}\\{entry.sAMAccountName}"
        authentication = ldap3.NTLM
    else:
        user = entry.entry_dn
        authentication = ldap3.SIMPLE
    check_bind(settings, user, authentication, password)


def check_legacy_password(settings, person, password):
    """
    Check the password of a person by binding with an identity built from
    its desktop login, without any search: the legacy LDAP login. Then look
    at the bound entry through that same connection and return why the
    sync would deactivate it, or None (see get_legacy_refusal). The sync
    never deactivates a protected account: its password is enough.
    """
    desktop_login = person["desktop_login"]
    if settings["LDAP_IS_AD_SIMPLE"]:
        bound_dn = f"cn={desktop_login},{settings['LDAP_BASE_DN']}"
        user = bound_dn
        authentication = ldap3.SIMPLE
    elif settings["LDAP_IS_AD"]:
        bound_dn = None
        user = f"{settings['LDAP_DOMAIN']}\\{desktop_login}"
        authentication = ldap3.NTLM
    else:
        bound_dn = f"uid={desktop_login},{settings['LDAP_BASE_DN']}"
        user = bound_dn
        authentication = ldap3.SIMPLE
    conn = bind_user(settings, user, authentication, password)
    try:
        if person["email"] in config.PROTECTED_ACCOUNTS:
            return None
        return get_legacy_refusal(conn, settings, bound_dn, desktop_login)
    finally:
        conn.unbind()


def get_legacy_refusal(conn, settings, bound_dn, desktop_login):
    """
    Why the sync would deactivate the bound entry: "out of LDAP_GROUP" or
    "inactive". None when the connection proves neither. The legacy login
    checked the password only: an entry, a group or a status the user
    cannot read, or an entry without any status, keeps letting it in.
    """
    entry = read_bound_entry(conn, settings, bound_dn, desktop_login)
    if is_out_of_group(conn, settings, entry, bound_dn):
        return "out of LDAP_GROUP"
    if entry is not None and is_explicitly_inactive(entry, settings):
        return "inactive"
    return None


def read_bound_entry(conn, settings, bound_dn, desktop_login):
    """
    Entry the connection is bound with, with its status attribute: the bound
    DN itself, or after an NTLM bind the single entry of the sAMAccountName
    (unique in the domain). None when it cannot be read.
    """
    if bound_dn is None:
        base = settings["LDAP_BASE_DN"]
        login = escape_filter_chars(desktop_login)
        search_filter = f"(sAMAccountName={login})"
        scope = ldap3.SUBTREE
    else:
        base = bound_dn
        search_filter = "(objectClass=*)"
        scope = ldap3.BASE
    if is_ad(settings):
        attributes = ["userAccountControl"]
    else:
        attributes = ["organizationalStatus"]
    try:
        entries = search_directory(
            conn,
            settings,
            compact_dn(base),
            search_filter,
            attributes,
            scope=scope,
        )
    except (
        ldap3.core.exceptions.LDAPOperationResult,
        ldap3.core.exceptions.LDAPInvalidDnError,
    ):
        return None
    if len(entries) != 1:
        return None
    return entries[0]


def is_out_of_group(conn, settings, entry, bound_dn):
    """
    Whether the connection proves that the bound entry is out of the
    configured group. A group the user cannot read proves nothing, nor does
    an Active Directory entry the user cannot read. Nor does an OpenLDAP
    group whose members the user cannot read. A group name shared by several
    groups still raises.
    """
    group = settings["LDAP_GROUP"]
    if len(group) == 0:
        return False
    try:
        if is_ad(settings):
            if entry is None:
                return False
            check_group_exists(conn, settings)
            entries = search_directory(
                conn,
                settings,
                compact_dn(entry.entry_dn),
                build_member_of_filter(settings, group),
                ldap3.NO_ATTRIBUTES,
                scope=ldap3.BASE,
            )
            return len(entries) == 0
        members = get_group_member_dns(conn, settings)
        dn = bound_dn if entry is None else entry.entry_dn
        return normalize_dn(dn) not in members
    except LdapAmbiguousGroupException:
        raise
    except (
        LdapGroupNotFoundException,
        ldap3.core.exceptions.LDAPOperationResult,
    ) as exception:
        current_app.logger.warning(
            f"LDAP legacy login: LDAP_GROUP cannot be checked through the "
            f"connection of the user, it is skipped: {exception}"
        )
        return False


def is_explicitly_inactive(entry, settings):
    """
    Whether the entry carries a status that marks it inactive: the disabled
    flag of userAccountControl on Active Directory, an organizationalStatus
    other than active on OpenLDAP. An entry without status is not.
    """
    values = entry.entry_attributes_as_dict
    if is_ad(settings):
        flags = values.get("userAccountControl", [])
        return len(flags) > 0 and bool(int(flags[0]) & 2)
    statuses = [
        str(status).lower()
        for status in values.get("organizationalStatus", [])
    ]
    return len(statuses) > 0 and "active" not in statuses


def check_bind(settings, user, authentication, password):
    """
    Check a password by binding with the given identity, see bind_user.
    """
    bind_user(settings, user, authentication, password).unbind()


def bind_user(settings, user, authentication, password):
    """
    Return a connection bound with the given identity and password, through
    the same connection settings as the service account (TLS, timeouts). An
    empty password makes an unauthenticated bind (RFC 4513, 5.1.2) that some
    directories accept: it is refused before any bind.
    """
    if not password:
        raise WrongPasswordException()
    try:
        return connect(
            settings, user, password, authentication, get_info=ldap3.NONE
        )
    except ldap3.core.exceptions.LDAPInvalidCredentialsResult:
        raise WrongPasswordException()


def find_ldap_person(user):
    """
    Return the person matching a directory user (by LDAP uid, then desktop
    login, then each email) or None. Refuse local accounts and protected
    accounts.
    """
    person = find_person(user)
    if person is not None and (
        not person["is_generated_from_ldap"]
        or person["email"] in config.PROTECTED_ACCOUNTS
    ):
        current_app.logger.error(
            f"LDAP login refused for {user['desktop_login']}: "
            f"person {person['id']} is not managed by LDAP."
        )
        raise LdapAccountConflictException()
    return person


def is_role_managed(user, person):
    """
    Whether the directory sets the role of the person: a role group is
    configured and the person is an LDAP person, not a protected account.
    A client or a vendor whose role has no group keeps it: the user role,
    given out of any role group, would raise its rights.
    """
    if (
        "role" not in user
        or not person["is_generated_from_ldap"]
        or person["email"] in config.PROTECTED_ACCOUNTS
    ):
        return False
    if user["role"] == "user" and person["role"] in ("client", "vendor"):
        managed_roles = [role for role, _ in get_role_groups(get_settings())]
        return person["role"] in managed_roles
    return True


def get_sync_conflict(person):
    """
    Why the sync must leave the given person untouched, or None. Protected
    accounts must be local accounts, out of the directory. A local account
    matching a directory user is never taken over: its owner may not be
    the directory user.
    """
    if person["email"] in config.PROTECTED_ACCOUNTS:
        return (
            f"{person['email']} is in PROTECTED_ACCOUNTS: protected "
            "accounts must be local accounts, out of the directory sync"
        )
    if not person["is_generated_from_ldap"]:
        return (
            f"{person['email']} is a local account that matches a "
            "directory user"
        )
    return None


def find_person(user):
    """
    Return the person of the given directory user, found by LDAP uid, then
    by desktop login, then by email. Return None if no person matches.
    """
    try:
        return persons_service.get_person_by_ldap_uid(user["ldap_uid"])
    except PersonNotFoundException:
        pass
    try:
        return persons_service.get_person_by_desktop_login(
            user["desktop_login"]
        )
    except PersonNotFoundException:
        pass
    for mail in user["emails"]:
        try:
            return persons_service.get_person_by_email(mail)
        except PersonNotFoundException:
            pass
    return None


def get_sync_fields(user, person):
    """
    Fields the sync gives the person of a directory user. The role is in
    them only when the directory manages it.
    """
    fields = {
        "email": user["email"],
        "first_name": user["first_name"],
        "last_name": user["last_name"],
        "active": user["active"],
        "is_generated_from_ldap": True,
        "desktop_login": user["desktop_login"],
        "ldap_uid": user["ldap_uid"],
    }
    if is_role_managed(user, person):
        fields["role"] = user["role"]
    return fields


def plan_sync(users, skipped_entries):
    """
    Decide what the sync does with the persons, without any change: the
    command applies this plan, and a dry run can print it. Return a dict:

    - left: the messages about the persons left untouched, the protected
      and local accounts and the persons whose directory entry is skipped,
    - disable: the active LDAP persons whose user is not in the directory,
    - update: the person, user and fields of each person found, fields
      being the values the sync gives it (unchanged ones included),
    - create: the active users that have no person,
    - ignored: the inactive users that have no person.
    """
    plan = {
        "left": [],
        "disable": [],
        "update": [],
        "create": [],
        "ignored": [],
    }
    found_ids = []
    for user in sorted(users, key=lambda k: k["active"]):
        person = find_person(user)
        if person is None:
            if user["active"]:
                plan["create"].append(user)
            else:
                plan["ignored"].append(user)
            continue
        found_ids.append(person["id"])
        conflict = get_sync_conflict(person)
        if conflict is None:
            plan["update"].append(
                {
                    "person": person,
                    "user": user,
                    "fields": get_sync_fields(user, person),
                }
            )
        else:
            plan["left"].append(
                f"User {user['desktop_login']} left untouched: {conflict}."
            )

    for person in (
        Person.query.filter_by(is_generated_from_ldap=True, active=True)
        .filter(not_(Person.id.in_(found_ids)))
        .all()
    ):
        person = person.serialize()
        conflict = get_sync_conflict(person)
        if conflict is not None:
            plan["left"].append(
                f"User {person['desktop_login']} not found in LDAP, left "
                f"untouched: {conflict}."
            )
            continue
        skipped_entry = find_skipped_entry(person, skipped_entries)
        if skipped_entry is not None:
            plan["left"].append(
                f"User {person['desktop_login']} left untouched: the entry "
                f"{skipped_entry['dn']} has no "
                f"{skipped_entry['missing_attribute']} attribute."
            )
            continue
        plan["disable"].append(person)
    return plan


def describe_sync_error(settings, exception):
    """
    Why the directory cannot be read for a sync, and the settings to check.
    """
    server = f"{settings['LDAP_HOST']}:{settings['LDAP_PORT']}"
    errors = ldap3.core.exceptions
    if isinstance(exception, LdapConfigurationException):
        return f"{exception}."
    if isinstance(exception, LdapAmbiguousGroupException):
        return f"{exception}"
    if isinstance(exception, LdapUnreadableGroupException):
        return (
            f"{exception}: let LDAP_USER read this attribute, or add a "
            "member to the group."
        )
    if isinstance(exception, LdapGroupNotFoundException):
        return (
            f"{exception}. Check LDAP_GROUP, the LDAP_*_GROUP settings and "
            "LDAP_BASE_DN."
        )
    if isinstance(exception, errors.LDAPSocketReceiveError):
        return (
            f"{server} did not answer within LDAP_TIMEOUT "
            f"({settings['LDAP_TIMEOUT']} s)."
        )
    if isinstance(
        exception,
        (
            errors.LDAPSizeLimitExceededResult,
            errors.LDAPTimeLimitExceededResult,
        ),
    ):
        return (
            f"{server} cut a search short ({exception.description}): raise "
            "its size and time limits for LDAP_USER."
        )
    if isinstance(exception, errors.LDAPReferralResult):
        return (
            f"{server} refers the search to another server that cannot be "
            "followed: check LDAP_BASE_DN, LDAP_FOLLOW_REFERRALS and "
            "LDAP_ALLOWED_REFERRAL_HOSTS."
        )
    if isinstance(exception, errors.LDAPStartTLSError):
        return (
            f"StartTLS failed on {server}: check LDAP_START_TLS, "
            f"LDAP_VERIFY_CERTIFICATES and LDAP_CA_FILE ({exception})."
        )
    if isinstance(exception, errors.LDAPSSLConfigurationError):
        return f"TLS configuration error: {exception}."
    if isinstance(exception, errors.LDAPSocketOpenError):
        return (
            f"cannot connect to {server} within LDAP_CONNECT_TIMEOUT "
            f"({settings['LDAP_CONNECT_TIMEOUT']} s), or TLS failed: "
            f"{exception}."
        )
    if isinstance(
        exception, (errors.LDAPBindError, errors.LDAPInvalidCredentialsResult)
    ):
        return (
            "the service account bind failed: check LDAP_USER and "
            "LDAP_PASSWORD."
        )
    if isinstance(
        exception, (errors.LDAPAttributeError, errors.LDAPInvalidFilterError)
    ):
        return (
            "check LDAP_USER_FILTER and the LDAP_*_ATTRIBUTE settings "
            f"({exception})."
        )
    return f"{type(exception).__name__}: {exception}."


def provision_person(user, person=None):
    """
    Create the person of a directory user, or update the existing one.
    Return the person id.
    """
    if person is None:
        if not user["active"]:
            raise InactiveUserException()
        if persons_service.is_user_limit_reached():
            raise IsUserLimitReachedException()
        created = persons_service.create_person(
            user["email"],
            "default".encode("utf-8"),
            user["first_name"],
            user["last_name"],
            role=user.get("role", "user"),
            desktop_login=user["desktop_login"],
            is_generated_from_ldap=True,
            ldap_uid=user["ldap_uid"],
            active=True,
        )
        return created["id"]

    if (
        not person["active"]
        and user["active"]
        and persons_service.is_user_limit_reached()
    ):
        raise IsUserLimitReachedException()
    if user["email"] != person["email"]:
        try:
            holder = persons_service.get_person_by_email(user["email"])
        except PersonNotFoundException:
            holder = None
        if holder is not None and holder["id"] != person["id"]:
            current_app.logger.error(
                f"LDAP login refused for {user['desktop_login']}: the "
                f"directory email belongs to person {holder['id']}, not to "
                f"person {person['id']}."
            )
            raise LdapAccountConflictException()
    if person["ldap_uid"] and person["ldap_uid"] != user["ldap_uid"]:
        current_app.logger.warning(
            f"ldap_uid of person {person['id']} changed from "
            f"{person['ldap_uid']} to {user['ldap_uid']}."
        )
    fields = get_sync_fields(user, person)
    if any(person[key] != value for key, value in fields.items()):
        persons_service.update_person(
            person["id"], fields, bypass_protected_accounts=False
        )
    return person["id"]


def deactivate_person(person):
    """
    Disable a person that is no longer active in the directory.
    """
    if person["active"]:
        persons_service.update_person(person["id"], {"active": False})
        current_app.logger.info(
            f"User {person['desktop_login']} disabled (inactive in LDAP)."
        )
