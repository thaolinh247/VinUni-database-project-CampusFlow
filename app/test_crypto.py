"""Tests for app/crypto.py (no database needed).   python3 app/test_crypto.py"""
import base64
import io
import logging
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crypto as C  # noqa: E402

TESTS, failures = [], []


def test(name):
    def deco(fn):
        TESTS.append((name, fn)); return fn
    return deco


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail(what)


def raises(exc, fn, *a):
    try:
        fn(*a)
    except exc as e:
        return e
    raise Fail(f'{fn.__name__} did not raise {exc.__name__}')


def k64():
    return base64.b64encode(os.urandom(32)).decode()


def env(**over):
    e = dict(CF_HMAC_PLATE_KEY=k64(), CF_HMAC_CARD_KEY=k64(), CF_HMAC_CODE_KEY=k64(),
             CF_ENC_KEY=k64(), CF_ENC_KEY_ID='1')
    e.update(over)
    return e


KEYS = C.load_keys(env())
PLATE = '30A-123.45'


@test('K1 keys: missing, not base64, wrong length, bad id, reused key -> refused at start-up')
def _():
    e = env(); del e['CF_HMAC_CARD_KEY']
    check('CF_HMAC_CARD_KEY' in str(raises(C.CryptoConfigError, C.load_keys, e)), 'missing named')
    raises(C.CryptoConfigError, C.load_keys, env(CF_ENC_KEY='not base64!!'))
    raises(C.CryptoConfigError, C.load_keys, env(CF_ENC_KEY=base64.b64encode(os.urandom(16)).decode()))
    for bad in ('0', '256', 'x'):
        raises(C.CryptoConfigError, C.load_keys, env(CF_ENC_KEY_ID=bad))
    same = k64()
    raises(C.CryptoConfigError, C.load_keys, env(CF_HMAC_PLATE_KEY=same, CF_ENC_KEY=same))
    raises(C.CryptoConfigError, C.load_keys, env(CF_HMAC_PLATE_KEY=same, CF_HMAC_CODE_KEY=same))
    check('***' in repr(KEYS) and str(KEYS.hmac_plate) not in repr(KEYS), 'keys not in repr')


@test('N1 plate normalization: different spellings, same HMAC; invalid plates refused')
def _():
    spellings = ['30A-123.45', '30a12345', ' 30A 123 45 ', '30A-12345']
    check(len({C.plate_hmac(KEYS, p) for p in spellings}) == 1, 'same HMAC')
    check(C.plate_hmac(KEYS, '30A-123.46') != C.plate_hmac(KEYS, PLATE), 'different plate, different HMAC')
    check(len(C.plate_hmac(KEYS, PLATE)) == 32, '32 bytes (BINARY(32))')
    for bad in ('', 'ABC', '3A12345', '30A1', '30A-123.45; DROP TABLE x'):
        e = raises(C.InvalidValue, C.normalize_plate, bad)
        check(bad not in str(e) or bad == '', 'input not echoed in the error')


@test('N2 masking: guards see province, series and last two digits only')
def _():
    for plate, masked in (('30A-123.45', '30A-***45'), ('29C1-234.56', '29C1-***56'), ('30A-1234', '30A-**34')):
        check(C.mask_plate(plate) == masked, f'{plate} -> {C.mask_plate(plate)}')


@test('N3 card UID and phone normalization')
def _():
    check(C.card_hmac(KEYS, '04:a2:5f:1b') == C.card_hmac(KEYS, '04A25F1B'), 'card spellings')
    raises(C.InvalidValue, C.normalize_card_uid, '04:A2:5F')
    raises(C.InvalidValue, C.normalize_card_uid, 'ZZZZZZZZ')
    for p in ('+84 912 345 678', '0912-345-678', '84912345678'):
        check(C.normalize_phone(p) == '0912345678', p)
    raises(C.InvalidValue, C.normalize_phone, '12345')


@test('H1 the three HMAC keys are separate: the same text gives three different HMACs')
def _():
    text = '30A12345'
    macs = {C.plate_hmac(KEYS, text), C.card_hmac(KEYS, '30A12345'), C.code_hmac(KEYS, text)}
    check(len(macs) == 3, 'domain separation')
    other = C.load_keys(env())
    check(C.plate_hmac(other, PLATE) != C.plate_hmac(KEYS, PLATE), 'another key, another HMAC')


@test('H2 access codes: random token shown once, only its HMAC stored')
def _():
    tokens = [C.new_access_code(KEYS) for _ in range(200)]
    check(len({t.reveal() for t, _ in tokens}) == 200, 'tokens unique')
    t, mac = tokens[0]
    check(len(t.reveal()) >= 22 and C.code_hmac(KEYS, t) == mac == C.code_hmac(KEYS, t.reveal()), 'hmac')
    check(t.reveal() not in repr(t) and t.reveal() not in f'{t}', 'token hidden in repr / format')


@test('E1 round trip; format = version | key_id | nonce(12) | ciphertext | tag(16)')
def _():
    blob = C.encrypt(KEYS, '30A12345', 'vehicles.plate_enc')
    check(blob[0] == 1 and blob[1] == 1, 'header')
    check(len(blob) == 2 + 12 + 8 + 16 and len(blob) <= 255, f'length {len(blob)}')
    check(C.decrypt(KEYS, blob, 'vehicles.plate_enc').reveal() == '30A12345', 'round trip')
    check(b'30A12345' not in blob, 'no plaintext in the blob')


@test('E2 a new random nonce every time: same plaintext, different ciphertext')
def _():
    blobs = {C.encrypt(KEYS, '30A12345', 'vehicles.plate_enc') for _ in range(500)}
    check(len(blobs) == 500, 'ciphertexts unique')
    check(len({b[2:14] for b in blobs}) == 500, 'nonces unique')


@test('E3 tampering, wrong column, wrong key, unknown version / key id -> DecryptError')
def _():
    blob = C.encrypt(KEYS, '0912345678', 'persons.phone_enc')
    for i in (0, 1, 5, 20, len(blob) - 1):
        bad = bytearray(blob); bad[i] ^= 0x01
        raises(C.DecryptError, C.decrypt, KEYS, bytes(bad), 'persons.phone_enc')
    raises(C.DecryptError, C.decrypt, KEYS, blob, 'guest_passes.visitor_phone_enc')
    raises(C.DecryptError, C.decrypt, C.load_keys(env()), blob, 'persons.phone_enc')
    raises(C.DecryptError, C.decrypt, KEYS, blob[:20], 'persons.phone_enc')
    raises(ValueError, C.encrypt, KEYS, 'x', 'persons.email')
    e = raises(C.DecryptError, C.decrypt, KEYS, blob, 'guest_passes.visitor_phone_enc')
    check('0912345678' not in str(e), 'no plaintext in the error')


@test('E4 key rotation: old ciphertext still decrypts with the retired key; flagged for re-encryption')
def _():
    e1 = env()
    old = C.load_keys(e1)
    blob = C.encrypt(old, '30A12345', 'vehicles.plate_enc')
    e2 = dict(e1, CF_ENC_KEY=k64(), CF_ENC_KEY_ID='2', CF_ENC_OLD_KEYS='1:' + e1['CF_ENC_KEY'])
    new = C.load_keys(e2)
    check(C.decrypt(new, blob, 'vehicles.plate_enc').reveal() == '30A12345', 'old blob readable')
    check(C.needs_reencrypt(new, blob), 'flagged')
    check(C.encrypt(new, 'x', 'vehicles.plate_enc')[1] == 2, 'new writes use key 2')
    raises(C.CryptoConfigError, C.load_keys, dict(e2, CF_ENC_OLD_KEYS='2:' + k64()))   # id clash


@test('S1 secrets never reach logs or tracebacks through Secret')
def _():
    stream = io.StringIO()
    lg = logging.getLogger('cf-test'); lg.addHandler(logging.StreamHandler(stream)); lg.setLevel(logging.INFO)
    phone = C.decrypt(KEYS, C.phone_enc(KEYS, '0912345678'), 'persons.phone_enc')
    token, _ = C.new_access_code(KEYS)
    lg.info('phone=%s token=%r f=%s', phone, token, f'{token}')
    try:
        raise RuntimeError(f'failed for {phone}')
    except RuntimeError:
        lg.exception('boom')
    out = stream.getvalue()
    check('0912345678' not in out and token.reveal() not in out, 'plaintext in log output')
    check('***' in out, 'masked marker present')


@test('S2 plate_columns gives exactly what vehicles needs')
def _():
    h, enc, masked = C.plate_columns(KEYS, '30a-123.45')
    check(h == C.plate_hmac(KEYS, PLATE) and masked == '30A-***45', 'hmac / masked')
    check(C.decrypt(KEYS, enc, 'vehicles.plate_enc').reveal() == '30A12345', 'stored normalized')


def main():
    for name, fn in TESTS:
        try:
            fn(); print('PASS |', name)
        except Fail as e:
            failures.append(name); print('FAIL |', name, '|', e)
        except Exception as e:
            failures.append(name); print('ERROR|', name, '|', repr(e)); traceback.print_exc()
    print(f'{len(TESTS) - len(failures)} passed, {len(failures)} failed')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
