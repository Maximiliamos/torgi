# Private document byte storage (offline building block)

The production writer stores an opaque text storage_key and a separate SHA-256
and length, but no byte store called from production. This module implements
only a local POSIX byte store. It does not collect, interpret, register, publish,
serve, download or schedule documents. No settings or application entry points
instantiate it; there is no default root. The production document review gate
and native source/role evidence contract remain unchanged.

Before any separately authorized future integration, the operator must provision
a service-owned 0700 directory on a private POSIX filesystem, not reachable via
any static files, web, proxy, shared export or backup publication path. Supply
all actual public/served roots (including aliases and resolved targets). Code
rejects overlapping paths, common public directory names, symlink root
components, unsafe writable ancestors and any root not owned privately by the
service UID. It deliberately refuses Windows rather than falling back to
insecure reparse-point behavior. Do not install on a shared/untrusted host or
bind-mount into a public service. The operator must verify the root's real mount
and serving topology; path checks cannot establish an unknown proxy alias.
Use private backups and access control as appropriate.

Example with synthetic bytes only:

    store = PrivateDocumentStorage(
        Path("/private-volume/document-bytes"),
        public_roots=(Path("/srv/web"), Path("/var/www")),
    )
    key = store.put(b"synthetic non-sensitive test only")
    assert store.read(key, size=33) == b"synthetic non-sensitive test only"

The key is exactly sha256:<64 lowercase hex digits>. No caller path is accepted.
Content is limited to 8 MiB per object; atomically publish via a no-replace hard
link from a new 0600 file within the same open directory. Writes are flushed and
fsynced; concurrent equal writes verify existing bytes and converge. Existing
file corruption or a collision fails closed, never overwrites. Reads require
the expected length and exact digest, check owner/mode and reject symlinks,
non-regular files or changed content. This is logical immutability, not a
filesystem WORM guarantee or protection against a privileged/compromised service
account. Abandoned temporary files after an interrupted process are private and
must be reviewed separately, not garbage-collected by this component.

The existing LotDocumentVersion.storage_key text field can hold this opaque
key; the writer's SHA-256 and size_bytes match read verification. The synthetic
SQLite test passes the key to the stock writer, reads the verified bytes back,
then invokes the existing exact-version offline interpreter for labelled price,
date and cadastral candidates. Source fields stay unchanged; same-size tampering
fails integrity verification. No integration or DB mutation is performed by
storage itself. Any future operator collector must establish
authorized source access, exact active lot, native lot-specific document role,
first-party link, verified supported MIME/size/hash and gate before retaining
any real bytes. Storage cannot establish those facts and must never become a
way to accept arbitrary documents. No genuine production corpus is claimed.
