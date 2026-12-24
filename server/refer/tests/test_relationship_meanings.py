import pytest
from app.core.security import ConflictError


@pytest.mark.parametrize('predicate',['related_to','conflict_with','maintained_by','core_family_with'])
def test_retired_relation_types_rejected(repo,now,predicate):
    with pytest.raises(ValueError):repo.save_relationship({'subject_id':'mom','object_id':'dad','predicate':predicate},now)


def test_pet_means_actual_pet_and_marital_types_are_exclusive(repo,now):
    with pytest.raises(ValueError):repo.save_relationship({'subject_id':'mom','object_id':'dad','predicate':'owns_pet'},now)
    repo.save_user({'id':'dog','names':['狗狗'],'entity_type':'pet','role':'known'},now)
    assert repo.save_relationship({'subject_id':'mom','object_id':'dog','predicate':'owns_pet'},now)['predicate']=='owns_pet'
    dating=repo.save_relationship({'subject_id':'mom','object_id':'dad','predicate':'partner_of'},now)
    with pytest.raises(ConflictError):repo.save_relationship({'subject_id':'dad','object_id':'mom','predicate':'spouse_of'},now)
    married=repo.save_relationship({**dating,'predicate':'spouse_of'},now,expected_version=dating['version'])
    assert married['predicate']=='spouse_of'


def test_retired_names_are_absent_from_prompt_and_profile_guidance(repo,now):
    import json
    from app.prompts.context import build_messages
    from app.prompts.tool_docs import profile_tool_docs
    messages=build_messages(repo,repo.user('mom'),'web','private',now,[])
    text=json.dumps([messages,profile_tool_docs()],ensure_ascii=False)
    for predicate in ('related_to','conflict_with','maintained_by'):
        assert predicate not in text
