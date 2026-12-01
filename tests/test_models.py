from housing_watch.models import Listing


def test_listing_text_is_one_line():
    lst = Listing("s", "1", " 1988 Anthony Avenue –\n Apt.  3D ", "https://x", address="1988 Anthony  Avenue\t")
    assert lst.title == "1988 Anthony Avenue – Apt. 3D"
    assert lst.address == "1988 Anthony Avenue"


def test_blank_address_is_none():
    assert Listing("s", "1", "t", "https://x", address="   ").address is None
    assert Listing("s", "1", "t", "https://x").address is None
