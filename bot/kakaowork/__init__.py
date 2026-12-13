"""KakaoWork client layer: REST client (api), inbound JWT check (verify), Card/Form rendering and event parsing (render).

KakaoWork is a notifications-and-approvals channel only: the bot cannot receive free text or files there.
Nothing here imports the bot core's wiring (main.py), so an adapter can sit on top later.
"""
