import unittest

from harness.agent import context


class Fit(unittest.TestCase):
    def test_small_prompt_is_untouched(self):
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
        self.assertEqual(context.fit(messages, [], 32768), 0)
        self.assertEqual(len(messages), 2)

    def test_old_tool_results_shrink_before_turns_go(self):
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "q"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
            {"role": "tool", "tool_call_id": "1", "content": "x" * 120000},
            {"role": "user", "content": "next"},
        ]
        context.fit(messages, [], 32768)
        self.assertEqual(len(messages), 5)
        self.assertLess(len(messages[3]["content"]), 400)

    def test_oldest_group_drops_with_its_results_and_last_stays(self):
        messages = [{"role": "system", "content": "s"}]
        for i in range(40):
            messages += [{"role": "assistant", "content": "", "tool_calls": [{"id": str(i)}]},
                         {"role": "tool", "tool_call_id": str(i), "content": "y" * 300}]
        messages.append({"role": "user", "content": "last"})
        tools = [{"function": {"name": "t", "description": "d" * 6000}}]
        context.fit(messages, tools, 4096)
        self.assertEqual(messages[-1]["content"], "last")
        self.assertNotEqual(messages[1]["role"], "tool")
        self.assertLess(len(messages), 81)


if __name__ == "__main__":
    unittest.main()
