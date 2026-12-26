import unittest

from services.fund_name_display import short_fund_name


class FundNameDisplayTests(unittest.TestCase):
    def test_short_fund_name_uses_known_portfolio_aliases(self) -> None:
        self.assertEqual(
            "Delta Consig.",
            short_fund_name("CONSIGNADO DELTA RECEIVABLES I FUNDO DE INVESTIMENTO EM DIREITOS CREDITÓRIOS"),
        )
        self.assertEqual(
            "MT Consig. I",
            short_fund_name("MT CONSIGNADO PRIVADO I FUNDO DE INVESTIMENTO EM DIREITOS CREDITÓRIOS"),
        )
        self.assertEqual(
            "MC II",
            short_fund_name(
                "MERCADO CRÉDITO II BRASIL FUNDO DE INVESTIMENTO EM DIREITOS CREDITÓRIOS DE RESPONSABILIDADE LIMITADA"
            ),
        )

    def test_short_fund_name_falls_back_to_clean_truncated_label(self) -> None:
        self.assertEqual(
            "EXEMPLO LONGO",
            short_fund_name("FUNDO DE INVESTIMENTO EM DIREITOS CREDITÓRIOS EXEMPLO LONGO RESPONSABILIDADE LIMITADA"),
        )

    def test_long_name_loses_its_legal_description_and_never_half_a_word(self) -> None:
        self.assertEqual("PNEUCASH", short_fund_name("PNEUCASH CLASSE ÚNICA FECHADA DE COTAS SUBORDINADAS"))
        self.assertEqual("ALFA CRÉDITO", short_fund_name("ALFA CRÉDITO CONSTRUTORAS INCORPORADORAS", max_length=16))

    def test_series_number_is_never_dropped_silently(self) -> None:
        self.assertTrue(short_fund_name("ALFA CRÉDITO CONSTRUTORAS INCORPORADORAS III", max_length=28).endswith("..."))
