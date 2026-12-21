# -*- coding: utf-8 -*-
"""prior_state 两种形态（dict / 对端字符串）都要读得出。"""
import io, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import prior


def test_dict_form():
    ps = {'连板数': 3, '断板': True, '5日涨幅': 32.5}
    assert prior.lianban(ps) == 3
    assert prior.is_broken(ps) is True
    assert prior.five_day_gain(ps) == 32.5


def test_str_form_lianban():
    assert prior.lianban('3连板+10.04%炸板5次尾盘回封，5日约+32.51%') == 3
    assert prior.lianban('2连板一字封死+9.98%，一字助攻1只') == 2
    assert prior.lianban('首板+9.99%') == 1
    assert prior.lianban('首板反包+10.07%炸板11次尾盘封，5日约+33.12%') == 1


def test_str_form_broken():
    assert prior.is_broken('3连板+10.04%炸板5次尾盘回封，5日约+32.51%') is False
    assert prior.is_broken('首板+10.10%炸板回封') is False
    assert prior.is_broken('首板+10.07%炸板11次尾盘封') is False
    assert prior.is_broken('昨日断板，今日低开') is True
    assert prior.is_broken('2连板炸板未回封') is True


def test_str_form_five_day():
    assert prior.five_day_gain('3连板+10.04%，5日约+32.51%') == 32.51
    assert prior.five_day_gain('首板+9.99%') is None


def test_none_and_garbage():
    assert prior.lianban(None) == 0
    assert prior.is_broken(None) is False
    assert prior.as_dict('随便一串') == {}
    assert prior.lianban('无描述') == 0


def test_real_prep_file_all_string():
    """真实对端 prep：groups[].stocks[].prior_state 全是字符串，不得抛异常。"""
    import glob
    fs = sorted(glob.glob('data/prep/next_auction_prep_*.json'))
    if not fs:
        return
    d = json.load(io.open(fs[-1], encoding='utf-8'))
    n = 0
    for g in d.get('groups', []):
        for s in g.get('stocks', []):
            prior.lianban(s.get('prior_state'))
            prior.is_broken(s.get('prior_state'))
            n += 1
    assert n > 0
