import pytest
from scripts.tool_scripts.scaffold_mcp import patch


def test_patch_keeps_successes_and_reports_only_failed_steps():
    value={'a':1,'rows':[1]};notes=[]
    patch(value,[{'op':'add','path':['a'],'value':2},
                 {'op':'replace','path':['b'],'value':3},
                 {'op':'remove','path':['missing']},
                 {'op':'replace','path':['rows',8],'value':4},
                 {'op':'add','path':['absent','child'],'value':0},
                 {'op':'add','path':['rows','-'],'value':5}],notes)
    assert value=={'a':2,'b':3,'rows':[1,4,5]}
    assert len(notes)==2 and notes[1]['步骤']==5 and notes[1]['路径']==['absent','child']


@pytest.mark.parametrize('path',[['delivery'],['delivery','revision'],['delivery','revision','x']])
def test_patch_protected_metadata_is_atomic(path):
    value={'a':1,'delivery':{'revision':'1'}}
    with pytest.raises(ValueError):patch(value,[{'op':'replace','path':['a'],'value':2},{'op':'remove','path':path}],[])
    assert value['a']==1
