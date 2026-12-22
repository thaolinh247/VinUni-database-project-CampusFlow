"""CampusFlow application-layer crypto: keyed HMAC for lookups, AES-256-GCM for stored values.

No raw plate, card UID, access code or phone number ever reaches the database:

    value          stored as                                  used for
    plate          plate_hmac  (HMAC-SHA256, plate key)        gate lookup by plate
                   plate_enc   (AES-256-GCM)                  admin / owner display
                   plate_masked (e.g. 30A-***45)              guards, no key needed
    card UID       card_uid_hmac (HMAC-SHA256, card key)      gate lookup
    access code    code_hmac   (HMAC-SHA256, code key)        gate lookup; the token is shown
                                                               to the owner once, never stored
    phone          phone_enc / visitor_phone_enc (AES-GCM)    display only (no lookup)

Keys (environment or .env, never the repository; base64 of exactly 32 random bytes):
    CF_HMAC_PLATE_KEY, CF_HMAC_CARD_KEY, CF_HMAC_CODE_KEY   one key per purpose
    CF_ENC_KEY, CF_ENC_KEY_ID (1..255)                      current encryption key
    CF_ENC_OLD_KEYS (optional) "id:base64,id:base64"        retired keys, decrypt only
Generate one key:  python3 -c "import base64,os; print(base64.b64encode(os.urandom(32)).decode())"
Missing, malformed or reused keys stop the app at start-up (load_keys raises).

*_enc format (bytes):  version(1) = 0x01 | key_id(1) | nonce(12) | ciphertext | tag(16)
The header and the column name are authenticated data, so a ciphertext copied into another
column, or with an edited header, fails to decrypt. A plate takes about 40 bytes.
HMAC keys cannot be rotated without recomputing every stored HMAC; the encryption key can
(new CF_ENC_KEY / CF_ENC_KEY_ID, old key moved to CF_ENC_OLD_KEYS).
"""
import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = 1
NONCE_LEN = 12
TAG_LEN = 16
KEY_LEN = 32
AAD_PREFIX = b'campusflow:'

# columns that hold ciphertext (the column name is part of the authenticated data)
COLUMNS = {'vehicles.plate_enc', 'persons.phone_enc', 'guest_passes.visitor_phone_enc'}


class CryptoConfigError(Exception):
    """Keys missing or invalid. Raised at start-up; the app must not run."""


class DecryptError(Exception):
    """Ciphertext rejected (tampered, wrong column, unknown key). Carries no plaintext."""


class InvalidValue(ValueError):
    """Input does not look like a plate / card UID / phone. The message never repeats it."""


class Secret:
    """Wraps a sensitive string so it cannot leak through print(), logging or a traceback
    that formats it. Use .reveal() only where the raw value is really needed."""
    __slots__ = ('_v',)

    def __init__(self, value):
        self._v = value.reveal() if isinstance(value, Secret) else str(value)

    def reveal(self):
        return self._v

    def __repr__(self):
        return 'Secret(***)'

    __str__ = __repr__

    def __format__(self, spec):
        return '***'

    def __eq__(self, other):
        return isinstance(other, Secret) and hmac.compare_digest(self._v.encode(), other._v.encode())

    def __hash__(self):
        return hash(('Secret', hashlib.sha256(self._v.encode()).digest()))


def _raw(value):
    return value.reveal() if isinstance(value, Secret) else value


# ---------------------------------------------------------------- normalization

_PLATE = re.compile(r'^(\d{2})([A-Z]{1,2}\d??)(\d{4,5})$')   # lazy: 30A12345 = 30A + 12345


def normalize_plate(plate):
    """'30A-123.45' / '30a 12345' -> '30A12345'. Same vehicle, same HMAC.
    Accepts Vietnamese plates: 2-digit province, series (letters + optional digit), 4-5 digits."""
    s = re.sub(r'[\s.\-]', '', _raw(plate)).upper()
    if not _PLATE.match(s):
        raise InvalidValue('not a valid plate')
    return s


def normalize_card_uid(uid):
    """Reader output '04:a2:5f:1b' / '04-A2-5F-1B' -> '04A25F1B' (hex, even length, 4-10 bytes)."""
    s = re.sub(r'[\s:\-]', '', _raw(uid)).upper()
    if not re.fullmatch(r'(?:[0-9A-F]{2}){4,10}', s):
        raise InvalidValue('not a valid card UID')
    return s


def normalize_phone(phone):
    """'+84 912 345 678' / '0912-345-678' -> '0912345678'."""
    s = re.sub(r'[\s.\-()]', '', _raw(phone))
    if s.startswith('+84'):
        s = '0' + s[3:]
    elif s.startswith('84') and len(s) == 11:
        s = '0' + s[2:]
    if not re.fullmatch(r'0\d{9,10}', s):
        raise InvalidValue('not a valid phone number')
    return s


def mask_plate(plate):
    """'30A-123.45' -> '30A-***45': province + series, then the last two digits."""
    m = _PLATE.match(normalize_plate(plate))
    province, series, digits = m.groups()
    return f'{province}{series}-{"*" * (len(digits) - 2)}{digits[-2:]}'


# ---------------------------------------------------------------- keys

def _decode_key(name, value):
    try:
        key = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise CryptoConfigError(f'{name} is not valid base64') from None
    if len(key) != KEY_LEN:
        raise CryptoConfigError(f'{name} must be {KEY_LEN} bytes (got {len(key)})')
    return key


@dataclass(frozen=True)
class Keys:
    hmac_plate: bytes = field(repr=False)
    hmac_card: bytes = field(repr=False)
    hmac_code: bytes = field(repr=False)
    enc_key_id: int
    enc_keys: dict = field(repr=False)          # key_id -> key (current + retired)

    def __repr__(self):
        return f'Keys(enc_key_id={self.enc_key_id}, keys=***)'


def load_keys(env=None):
    """Read and check every key. Raises CryptoConfigError; call once at start-up."""
    env = os.environ if env is None else env
    missing = [n for n in ('CF_HMAC_PLATE_KEY', 'CF_HMAC_CARD_KEY', 'CF_HMAC_CODE_KEY',
                           'CF_ENC_KEY', 'CF_ENC_KEY_ID') if not env.get(n)]
    if missing:
        raise CryptoConfigError('missing: ' + ', '.join(missing))
    plate = _decode_key('CF_HMAC_PLATE_KEY', env['CF_HMAC_PLATE_KEY'])
    card = _decode_key('CF_HMAC_CARD_KEY', env['CF_HMAC_CARD_KEY'])
    code = _decode_key('CF_HMAC_CODE_KEY', env['CF_HMAC_CODE_KEY'])
    enc = _decode_key('CF_ENC_KEY', env['CF_ENC_KEY'])
    try:
        key_id = int(env['CF_ENC_KEY_ID'])
    except ValueError:
        raise CryptoConfigError('CF_ENC_KEY_ID must be a number') from None
    if not 1 <= key_id <= 255:
        raise CryptoConfigError('CF_ENC_KEY_ID must be 1..255')
    enc_keys = {key_id: enc}
    for item in filter(None, (env.get('CF_ENC_OLD_KEYS') or '').split(',')):
        kid, _, val = item.strip().partition(':')
        if not kid.isdigit() or not 1 <= int(kid) <= 255 or int(kid) in enc_keys:
            raise CryptoConfigError('CF_ENC_OLD_KEYS: bad or duplicate key id')
        enc_keys[int(kid)] = _decode_key(f'CF_ENC_OLD_KEYS[{kid}]', val)
    all_keys = [plate, card, code] + list(enc_keys.values())
    if len(set(all_keys)) != len(all_keys):
        raise CryptoConfigError('every key must be different (HMAC keys and encryption keys)')
    return Keys(plate, card, code, key_id, enc_keys)


# ---------------------------------------------------------------- HMAC

def _mac(key, text):
    return hmac.new(key, text.encode('utf-8'), hashlib.sha256).digest()


def plate_hmac(keys, plate):
    """32 bytes for vehicles.plate_hmac and for gate lookups."""
    return _mac(keys.hmac_plate, normalize_plate(plate))


def card_hmac(keys, uid):
    return _mac(keys.hmac_card, normalize_card_uid(uid))


def code_hmac(keys, token):
    return _mac(keys.hmac_code, _raw(token))


def new_access_code(keys):
    """(token, hmac): show the token to the owner once (QR code); store only the HMAC."""
    token = Secret(secrets.token_urlsafe(16))
    return token, code_hmac(keys, token)


# ---------------------------------------------------------------- AES-256-GCM

def _aad(header, column):
    if column not in COLUMNS:
        raise ValueError(f'unknown encrypted column {column!r}')
    return AAD_PREFIX + column.encode() + b'|' + header


def encrypt(keys, plaintext, column):
    """plaintext (str or Secret) -> bytes for the *_enc column `column` ('table.column')."""
    header = bytes([VERSION, keys.enc_key_id])
    nonce = os.urandom(NONCE_LEN)
    ct = AESGCM(keys.enc_keys[keys.enc_key_id]).encrypt(
        nonce, _raw(plaintext).encode('utf-8'), _aad(header, column))
    return header + nonce + ct


def decrypt(keys, blob, column):
    """bytes from the *_enc column -> Secret. Raises DecryptError (no plaintext in it)."""
    blob = bytes(blob)
    if len(blob) < 2 + NONCE_LEN + TAG_LEN:
        raise DecryptError('ciphertext too short')
    version, key_id = blob[0], blob[1]
    if version != VERSION:
        raise DecryptError(f'unknown format version {version}')
    key = keys.enc_keys.get(key_id)
    if key is None:
        raise DecryptError(f'unknown key id {key_id}')
    try:
        pt = AESGCM(key).decrypt(blob[2:2 + NONCE_LEN], blob[2 + NONCE_LEN:], _aad(blob[:2], column))
    except InvalidTag:
        raise DecryptError('ciphertext rejected (tampered, wrong column or wrong key)') from None
    return Secret(pt.decode('utf-8'))


# ---------------------------------------------------------------- helpers for the app

def plate_columns(keys, plate):
    """Everything vehicles needs for one plate: (plate_hmac, plate_enc, plate_masked)."""
    norm = normalize_plate(plate)
    return plate_hmac(keys, norm), encrypt(keys, norm, 'vehicles.plate_enc'), mask_plate(norm)


def phone_enc(keys, phone, column='persons.phone_enc'):
    return None if phone is None else encrypt(keys, normalize_phone(phone), column)


def needs_reencrypt(keys, blob):
    """True when a stored value uses a retired key (re-encrypt it after a key rotation)."""
    return blob is not None and bytes(blob)[1] != keys.enc_key_id
