"""The "brain" of the agent. For now it is a script from the task file.

To plug in a real LLM, write another class with the same next_turn method:
keep the conversation in the object, add last_result to it, ask the LLM for the
next turn (within seconds_left), and translate the answer to a turn.
"""


class Model:
    def next_turn(self, last_result, seconds_left):
        """Return what the agent does next:

            {"text": "..."}                                    it says something
            {"tool_call": {"name": "...", "args": {...}}}      it uses a tool
            None                                               it is finished

        last_result is the text that the previous tool call gave back, or None
        when the previous turn was not a tool call.
        """
        raise NotImplementedError


class ScriptedModel(Model):
    """Plays the turns of a script and does not look at tool results."""

    def __init__(self, script):
        self.turns = list(script)
        self.position = 0

    def next_turn(self, last_result, seconds_left):
        if self.position == len(self.turns):
            return None
        turn = self.turns[self.position]
        self.position += 1
        # A null in the script is a mistake, not the end of the script.
        return {} if turn is None else turn
