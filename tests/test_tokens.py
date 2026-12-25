"""A token's shape: identity.secret, as an Authorization header carries it."""

import pytest

from halyard_cloud import tokens


def test_a_token_is_read_as_its_identity_and_its_secret():
    assert tokens.read(b"Bearer web_1-A.s3cret") == ("web_1-A", b"s3cret")


def test_the_longest_identity_and_secret_are_read():
    assert tokens.read(b"Bearer " + b"i" * 64 + b"." + b"s" * 512) == ("i" * 64, b"s" * 512)


def test_the_secret_is_everything_after_the_first_dot():
    assert tokens.read(b"Bearer identity.a.secret.with.dots") == ("identity", b"a.secret.with.dots")


NOT_TOKENS = {
    "no-header": None,
    "an-empty-header": b"",
    "the-scheme-alone": b"Bearer",
    "the-scheme-and-a-space": b"Bearer ",
    "no-dot": b"Bearer identity",
    "no-secret": b"Bearer identity.",
    "no-identity": b"Bearer .secret",
    "another-scheme": b"Basic identity.secret",
    "no-scheme": b"identity.secret",
    "two-spaces-after-the-scheme": b"Bearer  identity.secret",
    "an-identity-of-65": b"Bearer " + b"i" * 65 + b".secret",
    "a-space-in-the-identity": b"Bearer iden tity.secret",
    "a-slash-in-the-identity": b"Bearer iden/tity.secret",
    "an-identity-that-is-not-ascii": b"Bearer iden\xc3\xa9tity.secret",
    "a-line-end-after-the-identity": b"Bearer identity\n.secret",
    "a-secret-of-513": b"Bearer identity." + b"s" * 513,
    "a-space-in-the-secret": b"Bearer identity.sec ret",
    "a-tab-in-the-secret": b"Bearer identity.sec\tret",
    "a-line-end-in-the-secret": b"Bearer identity.secret\n",
    "a-zero-byte-in-the-secret": b"Bearer identity.sec\x00ret",
    "a-delete-in-the-secret": b"Bearer identity.sec\x7fret",
}


@pytest.mark.parametrize("header", NOT_TOKENS.values(), ids=NOT_TOKENS.keys())
def test_what_is_not_written_as_a_token_is_not_read(header):
    assert tokens.read(header) is None


@pytest.mark.parametrize("kind", tokens.KINDS)
def test_a_token_cloud_makes_is_one_cloud_reads(kind):
    identity, secret = tokens.make(kind)
    assert identity.startswith(kind + "-")
    assert tokens.read(f"Bearer {identity}.{secret}".encode()) == (identity, secret.encode())


def test_the_digest_is_sha_256():
    assert tokens.digest(b"abc").hex() == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
