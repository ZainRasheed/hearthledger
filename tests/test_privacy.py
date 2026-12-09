import unittest

from hearthledger.privacy import hash_handle, mask_account


class MaskAccount(unittest.TestCase):
    def test_keeps_only_last_four_digits(self):
        self.assertEqual(mask_account("0000 1111 2222 3456"), "3456")

    def test_accepts_already_masked(self):
        self.assertEqual(mask_account("XXXXXX7890"), "7890")

    def test_too_short_raises(self):
        with self.assertRaises(ValueError):
            mask_account("12")


class HashHandle(unittest.TestCase):
    def test_same_handle_same_hash_case_insensitive(self):
        self.assertEqual(hash_handle("Shop.A@okbank", "salt"), hash_handle("shop.a@OKBANK ", "salt"))

    def test_salt_changes_hash(self):
        self.assertNotEqual(hash_handle("shop.a@okbank", "s1"), hash_handle("shop.a@okbank", "s2"))

    def test_hash_does_not_contain_handle(self):
        h = hash_handle("shop.a@okbank", "salt")
        self.assertNotIn("shop", h)
        self.assertEqual(len(h), 64)


if __name__ == "__main__":
    unittest.main()
