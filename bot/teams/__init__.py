"""Microsoft Teams client layer (Bot Framework REST connector), standalone and network-free to test.

`verify` authenticates inbound requests, `render` turns Card/Form into Adaptive Cards and Teams
activities into neutral dicts, `api` is the outbound REST client with its token handling.
Nothing here imports `bot.main` or the core; `bot/teams_adapter.py` wires these into `Messenger`.
"""
