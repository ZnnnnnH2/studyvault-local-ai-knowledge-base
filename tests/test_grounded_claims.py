import json
import unittest
from unittest.mock import patch

import study_share


class GroundedClaimsTest(unittest.TestCase):
    evidence=[{'id':1,'quote':'讲座主题为中文目录。'}, {'id':2,'quote':'实验手册写明：观测时间为 27 分钟。'}]

    def answer(self, claims):
        with patch.object(study_share,'model_names',return_value=['local']),patch.object(
                study_share,'json_http',return_value={'message':{'content':json.dumps({'claims':claims})}}):
            return study_share.answer_question('观测时间是多少分钟？',self.evidence,'local')

    def test_verify_quote_echo_numbers_and_only_return_used_sources(self):
        for sentence in ('观测时间是多少分钟？','观测时间为 72 分钟。','观测时间为 27 分钟。'):
            result=self.answer([dict(source=2,proof='观测时间为 27 分钟。',sentence=sentence)])
            self.assertEqual(result['answer'],'观测时间为 27 分钟。 [1]')
            self.assertEqual([c['id'] for c in result['citations']],[2])
        invalid=self.answer([dict(source=2,proof='不存在的支持原文',sentence='27 分钟。')])
        self.assertEqual(invalid['mode'],'evidence')
        self.assertTrue(invalid['notice'])

    def test_explicit_abstention_is_distinct_from_format_failure(self):
        self.assertEqual(self.answer([])['mode'],'insufficient')
        malformed=self.answer({})
        self.assertEqual(malformed['mode'],'evidence')
        with patch.object(self,'evidence',[{'id':1,'quote':'观测时间是多少分钟？'}]):
            self.assertEqual(self.answer([dict(source=1,proof='观测时间是多少分钟？',sentence='观测时间是多少分钟？')])['mode'],'insufficient')
