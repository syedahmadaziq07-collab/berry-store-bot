import ast
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, Mock

BOT = (Path(__file__).resolve().parents[1] / "bot.py").read_text(encoding="utf-8")
TREE = ast.parse(BOT)


def extract(*names, **extra):
    selected = [node for node in TREE.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert {n.name for n in selected} == set(names)
    ns = {"re": re, **extra}
    exec(compile(ast.Module(body=selected, type_ignores=[]), "bot.py", "exec"), ns)
    return ns


class CanvaEduCheckoutTests(TestCase):
    def test_scope_and_validation(self):
        ns = extract("_needs_canva_edu", "_valid_canva_email")
        scope, valid = ns["_needs_canva_edu"], ns["_valid_canva_email"]
        self.assertTrue(scope(2, 14))
        for pair in [(2, 13), (9, 14), (21, 33), (2, None)]:
            self.assertFalse(scope(*pair))
        for email in ["lucas@gmail.com", "user+tag@school.edu.my", "A.B@outlook.com"]:
            self.assertTrue(valid(email))
        for email in [None, "", "lucas", "a@b", "a@@b.com", "a b@b.com", ".a@b.com", "a..b@b.com", "a@-b.com", "a@b..com", "a@b.com\nother", "x"*65+"@b.com"]:
            self.assertFalse(valid(email))

    def test_text_retries_and_keeps_selected_variant(self):
        create = AsyncMock()
        ns = extract("_valid_canva_email", "_handle_canva_edu_email_text",
                     create_order=create,
                     InlineKeyboardMarkup=lambda rows: rows,
                     InlineKeyboardButton=lambda *a, **kw: kw)
        flow = {"product_id": 2, "variant_id": 14, "variant_label": "Education lifetime", "variant_price": 5.0}
        context = SimpleNamespace(user_data={"canva_edu_email_flow": flow})
        update = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
        consume = ns["_handle_canva_edu_email_text"]
        self.assertTrue(asyncio.run(consume(update, context, "bad")))
        self.assertIn("canva_edu_email_flow", context.user_data)
        create.assert_not_awaited()
        self.assertTrue(asyncio.run(consume(update, context, "lucas@gmail.com")))
        self.assertNotIn("canva_edu_email_flow", context.user_data)
        self.assertEqual(context.user_data["selected_variant_id"], 14)
        create.assert_awaited_once_with(update, context, 2, 1, variant_label="Education lifetime",
                                        variant_price=5.0, canva_edu_email="lucas@gmail.com")

    def test_owner_email_only_and_other_products_untouched(self):
        ns = extract("_needs_canva_edu", "_valid_canva_email", "_notify_canva_edu_owner",
                     ADMIN_ID=999, log=Mock())
        bot = SimpleNamespace(send_message=AsyncMock())
        context = SimpleNamespace(bot=bot)
        notify = ns["_notify_canva_edu_owner"]
        order = {"product_id": 2, "variant_id": 14, "canva_edu_email": "lucas@gmail.com"}
        asyncio.run(notify(context, order, "ORD123"))
        bot.send_message.assert_awaited_once_with(chat_id=999, text="lucas@gmail.com", parse_mode=None)
        bot.send_message.reset_mock()
        asyncio.run(notify(context, {**order, "variant_id": 13}, "ORD124"))
        bot.send_message.assert_not_awaited()
        asyncio.run(notify(context, {**order, "canva_edu_email": None}, "ORD125"))
        self.assertIn("email belum direkodkan", bot.send_message.await_args.kwargs["text"])

    def test_failed_owner_message_has_recovery_command(self):
        ns = extract("_needs_canva_edu", "_valid_canva_email", "_notify_canva_edu_owner",
                     ADMIN_ID=999, log=Mock())
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=[RuntimeError("transport"), None]))
        asyncio.run(ns["_notify_canva_edu_owner"](SimpleNamespace(bot=bot),
                    {"product_id": 2, "variant_id": 14, "canva_edu_email": "lucas@gmail.com"}, "ORD123"))
        self.assertIn("/canvaemail ORD123", bot.send_message.await_args.kwargs["text"])

    def test_integration_ordering_and_no_public_email(self):
        create = ast.get_source_segment(BOT, next(n for n in TREE.body if getattr(n, "name", "") == "create_order"))
        approve = ast.get_source_segment(BOT, next(n for n in TREE.body if getattr(n, "name", "") == "_approve_order_core"))
        self.assertLess(create.index("not _valid_canva_email(canva_edu_email)"), create.index('sb_post("orders"'))
        self.assertLess(create.index('{"canva_edu_email": canva_edu_email}'), create.index("if is_canva_edu:", create.index("Order created:")))
        self.assertLess(approve.index('{"status": "completed"}'), approve.index("await _notify_canva_edu_owner"))
        self.assertIn("text=[CANVA_EDU_EMAIL_REDACTED]", BOT)
        self.assertIn('await _start_canva_edu_email(update, context, pid, v)', BOT)

# The payment-safety workflow discovers test_berry_* modules.
from test_shop_checkout_integrity_20261123 import GenericCheckoutTests, CustomerRegistrationTests
