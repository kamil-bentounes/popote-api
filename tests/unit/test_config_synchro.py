"""La clé du jeton de synchro des gestes hors ligne : facultative, 32 octets, l'ancienne gardée 24 h."""

import base64
import logging

import pytest
from _commun import reglages
from pydantic import ValidationError

from popote_api.main import create_app

KEY = bytes(range(32))
PREVIOUS_KEY = bytes(range(32, 64))
KEY_B64 = base64.b64encode(KEY).decode()
PREVIOUS_KEY_B64 = base64.b64encode(PREVIOUS_KEY).decode()


def test_without_a_key_no_token_is_signed_nor_read() -> None:
    assert reglages("essai").sync_token_keys == ()


def test_an_empty_key_is_absent() -> None:
    assert reglages("essai", sync_token_key="", sync_token_key_previous="").sync_token_keys == ()


def test_the_key_signs_and_the_previous_one_still_reads() -> None:
    assert reglages("essai", sync_token_key=KEY_B64).sync_token_keys == (KEY,)
    configuration = reglages("essai", sync_token_key=KEY_B64, sync_token_key_previous=PREVIOUS_KEY_B64)
    assert configuration.sync_token_keys == (KEY, PREVIOUS_KEY)


def test_a_previous_key_alone_is_refused() -> None:
    with pytest.raises(ValidationError, match="sync_token_key_previous"):
        reglages("essai", sync_token_key_previous=PREVIOUS_KEY_B64)


@pytest.mark.parametrize("field", ["sync_token_key", "sync_token_key_previous"])
@pytest.mark.parametrize(
    "value",
    [
        base64.b64encode(b"trop court").decode(),
        "pas du base64 !",
        KEY_B64 + "AAAA",
        "@Microsoft.KeyVault(SecretUri=https://x/)",
    ],
)
def test_a_wrong_key_refuses_to_start_naming_the_variable_without_the_value(field: str, value: str) -> None:
    keys = {"sync_token_key": KEY_B64, field: value}
    with pytest.raises(ValidationError, match=field) as error:
        reglages("essai", **keys)
    assert value not in str(error.value)


def test_no_key_in_repr_nor_in_the_serialisation() -> None:
    configuration = reglages("essai", sync_token_key=KEY_B64, sync_token_key_previous=PREVIOUS_KEY_B64)
    everything = repr(configuration) + str(configuration.model_dump())
    assert KEY_B64 not in everything
    assert PREVIOUS_KEY_B64 not in everything


@pytest.mark.parametrize(("key", "warnings"), [(None, 1), (KEY_B64, 0)], ids=["without", "with"])
async def test_the_start_warns_once_without_a_key(
    caplog: pytest.LogCaptureFixture, key: str | None, warnings: int
) -> None:
    app = create_app(reglages("local", sync_token_key=key))

    with caplog.at_level(logging.WARNING, logger="popote_api.main"):
        async with app.router.lifespan_context(app):
            pass

    assert caplog.text.count("POPOTE_SYNC_TOKEN_KEY") == warnings
