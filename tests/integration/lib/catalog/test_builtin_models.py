from lib.catalog.builtin_models import list_builtin_models, set_builtin_model_enabled
from lib.db.repositories.builtin_provider_model_repo import BuiltinProviderModelRepository


async def test_toggle_preserves_url_input_preference(db_session):
    item = (await list_builtin_models(db_session, "kling"))[0]
    model_id = item.view.model_id
    await BuiltinProviderModelRepository(db_session).set_image_input_mode("kling", model_id, "url")
    updated = await set_builtin_model_enabled(db_session, "kling", model_id, False)
    assert not updated.enabled
    assert updated.image_input_mode == "url"
