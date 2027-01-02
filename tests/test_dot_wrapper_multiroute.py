# ruff: noqa: E701, E702
"""Independent actual wrapper races across OpenRouter, Meta and Fireworks."""
import threading
import unittest
from unittest.mock import patch

from harness.chat import governed_completion, chat
from harness.errors import HarnessError, ProviderUsageUnknown, ToolCancelled
from harness.spend import SpendGovernor
from tests._fake import FakeTransport

MODELS = ('openai/gpt-4.1', 'muse-spark-1.3',
          'accounts/fireworks/models/nemotron-lightning-3p5-30b-a3b')
PROMPT = 'hi'; TOKENS = 100
MSG = [{'role':'user','content':PROMPT}]

def body(cost):
    return {'choices':[{'message':{'content':'ok'},'finish_reason':'stop'}],
            'usage':{'cost':cost,'prompt_tokens':51,'completion_tokens':90}}

class WrapperMultiRoute(unittest.TestCase):
    def setUp(self):
        for name, value in [('resolve_meta_key','fixture-meta'),('resolve_fireworks_key','fixture-fw'),
                            ('reasoning_param_rejected',True)]:
            p=patch('harness.chat.'+name,return_value=value);p.start();self.addCleanup(p.stop)

    def cap(self, model):
        gov=SpendGovernor(FakeTransport(),'fixture',max_cost=10,meta_budget_usd=10,fireworks_budget_usd=10)
        worst,_=gov.preflight(PROMPT, [('fixture',model,TOKENS,0)])
        return worst*1.5,worst*.9

    def wrapped(self, fake, gov, model, **kw):
        return governed_completion(fake,'fixture',gov,model,PROMPT,TOKENS,**kw)

    def race(self, model, *, local_only=False):
        cap,charge=self.cap(model); entered,release=threading.Event(),threading.Event()
        class Blocking(FakeTransport):
            def post(self,*a,**kw):
                if not entered.is_set():
                    entered.set()
                    if not release.wait(3): raise RuntimeError('fixture timeout')
                return super().post(*a,**kw)
        fake=Blocking(posts=[body(charge),body(charge)])
        gov=SpendGovernor(fake,'fixture',max_cost=10 if local_only else cap,
                          meta_budget_usd=cap if local_only else 10,
                          fireworks_budget_usd=cap if local_only else 10)
        errors=[]
        def first():
            try: self.wrapped(fake,gov,model)
            except Exception as e: errors.append(e)
        t=threading.Thread(target=first);t.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertGreater(gov.outstanding,0)
            with self.assertRaises(HarnessError): self.wrapped(fake,gov,model)
        finally:
            release.set();t.join(3)
        self.assertFalse(t.is_alive());self.assertEqual(errors,[])
        self.assertEqual(len(fake.chat_posts()),1)
        self.assertAlmostEqual(gov.spent,charge);self.assertEqual(gov.outstanding,0)

    def test_shared_cap_concurrent_wrappers(self):
        for model in MODELS:
            with self.subTest(model=model):self.race(model)

    def test_local_provider_cap_concurrent_wrappers(self):
        for model in MODELS[1:]:
            with self.subTest(model=model):self.race(model,local_only=True)

    def test_normal_optout_no_duplicate(self):
        for model in MODELS:
            with self.subTest(model=model):
                cap,charge=self.cap(model);fake=FakeTransport(posts=[body(charge)])
                gov=SpendGovernor(fake,'fixture',max_cost=cap,meta_budget_usd=10,fireworks_budget_usd=10)
                _,r=chat(fake,'fixture',model,MSG,TOKENS,governor=gov,bill_to_governor=False)
                self.assertEqual(gov.spent,0);self.assertEqual(gov.outstanding,0)
                gov.record_actual(r['usage']['cost'],model)
                self.assertAlmostEqual(gov.spent,charge);self.assertEqual(len(fake.chat_posts()),1)

    def test_paid_missing_usage_refuses_and_retains(self):
        for model in MODELS:
            with self.subTest(model=model):
                cap,_=self.cap(model);fake=FakeTransport(posts=[{'choices':[{'message':{'content':'x'}}]}])
                gov=SpendGovernor(fake,'fixture',max_cost=cap,meta_budget_usd=10,fireworks_budget_usd=10)
                with self.assertRaises(ProviderUsageUnknown) as cm:self.wrapped(fake,gov,model)
                self.assertTrue(cm.exception.cost_accounted);self.assertGreater(gov.outstanding,0)
                with self.assertRaises(HarnessError):self.wrapped(fake,gov,model)
                self.assertEqual(len(fake.chat_posts()),1)

    def test_wrapper_known_and_unknown_exception_once(self):
        for model in MODELS:
            for mode in ('known','unknown'):
                with self.subTest(model=model,mode=mode):
                    cap,charge=self.cap(model)
                    class Lost(FakeTransport):
                        def post(self,url,api_key,payload,timeout=45):
                            self.calls.append(('POST',url,payload))
                            if mode=='known':raise ToolCancelled(known_cost=charge/10)
                            raise ProviderUsageUnknown('fixture lost', known_cost=charge/10)
                    fake=Lost();gov=SpendGovernor(fake,'fixture',max_cost=cap,meta_budget_usd=10,fireworks_budget_usd=10)
                    with self.assertRaises((ToolCancelled,ProviderUsageUnknown)) as cm:self.wrapped(fake,gov,model)
                    self.assertTrue(cm.exception.cost_accounted);self.assertAlmostEqual(gov.spent,charge/10)
                    self.assertEqual(len(fake.chat_posts()),1)
                    if mode=='unknown':self.assertGreater(gov.outstanding,0)
                    else:self.assertEqual(gov.outstanding,0)

    def test_wrapper_billed_overrun_preserves_content_once(self):
        for model in MODELS:
            with self.subTest(model=model):
                cap,_ = self.cap(model)
                fake=FakeTransport(posts=[body(cap*2)])
                gov=SpendGovernor(fake,'fixture',max_cost=cap,meta_budget_usd=10,fireworks_budget_usd=10)
                result=self.wrapped(fake,gov,model,preserve_billed_overrun=True)
                self.assertEqual(result['content'],'ok');self.assertIn('budget_overrun',result)
                self.assertAlmostEqual(gov.spent,cap*2);self.assertEqual(gov.overruns,1)
                self.assertEqual(gov.outstanding,0);self.assertEqual(len(fake.chat_posts()),1)

    def test_explicit_optout_exceptions_are_accounted_once(self):
        for model in MODELS:
            for mode in ('known','unknown'):
                with self.subTest(model=model,mode=mode):
                    cap,charge=self.cap(model)
                    class Lost(FakeTransport):
                        def post(self,url,api_key,payload,timeout=45):
                            self.calls.append(('POST',url,payload))
                            if mode=='known':raise ToolCancelled(known_cost=charge/10)
                            raise ProviderUsageUnknown('fixture lost',known_cost=charge/10)
                    fake=Lost();gov=SpendGovernor(fake,'fixture',max_cost=cap,meta_budget_usd=10,fireworks_budget_usd=10)
                    with self.assertRaises((ToolCancelled,ProviderUsageUnknown)) as cm:
                        chat(fake,'fixture',model,MSG,TOKENS,governor=gov,bill_to_governor=False)
                    self.assertTrue(cm.exception.cost_accounted);self.assertAlmostEqual(gov.spent,charge/10)
                    self.assertEqual(len(fake.chat_posts()),1)
                    if mode=='unknown':self.assertGreater(gov.outstanding,0)
                    else:self.assertEqual(gov.outstanding,0)

    def test_fireworks_billed_retry_then_lost_response_retains_prior_charge(self):
        model=MODELS[2];cap,charge=self.cap(model)
        class RetryLost(FakeTransport):
            def post(self,url,api_key,payload,timeout=45):
                self.calls.append(('POST',url,payload))
                if len(self.calls)==1:
                    return 400, {'error':{'message':'unsupported parameter: reasoning_effort'},
                                  'usage':{'cost':charge/10}}
                raise TimeoutError('fixture lost')
        fake=RetryLost();gov=SpendGovernor(fake,'fixture',max_cost=10,fireworks_budget_usd=10)
        with patch('harness.chat.reasoning_param_rejected',return_value=False), patch('harness.chat._effort_to_send',return_value='low'), patch('harness.chat.note_reasoning_param_rejection'):
            with self.assertRaises(ProviderUsageUnknown) as cm:self.wrapped(fake,gov,model)
        self.assertTrue(cm.exception.cost_accounted)
        self.assertAlmostEqual(gov.spent,charge/10)
        self.assertGreater(gov.outstanding,0);self.assertEqual(len(fake.chat_posts()),2)

if __name__=='__main__':unittest.main()
