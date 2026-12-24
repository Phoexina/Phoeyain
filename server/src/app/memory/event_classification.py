"""Conservative guard against saving a static relationship as an occurrence."""
import re


def is_relationship_statement(content):
    text=content.strip()
    if len(text)>240 or re.search(r'\d{4}[年/-]|成为|结婚|领证|确认|认识|创建|创造|改称|改名|赐姓|曾说|曾经|冒充|写入|参加|约定',text):
        return False
    return bool(re.search(r'(?:是|为).{0,25}(?:同事关系|同事|大学同学|小学同学|高中同学|同学关系|大学校友|大学室友|闺蜜|游戏CP|游戏中的CP|父亲|母亲|爸爸|妈妈|主人|伴侣|男友|女友|朋友)[。；;，,（(]|(?:和|与).{1,40}(?:是|为)(?:同事|同学|朋友|伴侣|游戏CP)[。！!]?$',text))
