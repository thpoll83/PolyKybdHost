"""Turning the text that waits on the keyboard into candidates (HID cmd 55, protocol v62).

packages   the dictionary and the font, downloaded when the user turns the setting on
japanese   kana -> candidates, with MeCab and the dictionary of Mozc
picks      what the user picked before
pictures   a candidate as the picture of a key

core/text_conversion.py talks to the keyboard."""
