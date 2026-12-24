from order_fulfillment.domain.common import Money, SequentialIdGenerator
from order_fulfillment.domain.payments import ChargeApproved, ChargeDeclined, GatewayRefund, SimulatedPaymentGateway


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def gateway() -> SimulatedPaymentGateway:
    return SimulatedPaymentGateway(SequentialIdGenerator("ch"))


def test_charge_approves_ordinary_token_and_records_the_money_taken() -> None:
    simulated = gateway()

    first = simulated.charge("key-1", eur(20575), "tok_visa")
    second = simulated.charge("key-2", eur(1380), "tok_mastercard")

    assert (first, second) == (ChargeApproved("ch-000001"), ChargeApproved("ch-000002"))
    assert simulated.charged == {"ch-000001": eur(20575), "ch-000002": eur(1380)}


def test_charge_declines_default_declining_tokens_with_their_reason_and_takes_no_money() -> None:
    simulated = gateway()

    assert simulated.charge("key-1", eur(20575), "tok_card_declined") == ChargeDeclined("card_declined")
    assert simulated.charge("key-2", eur(20575), "tok_insufficient_funds") == ChargeDeclined("insufficient_funds")
    assert simulated.charged == {}


def test_charge_uses_the_given_declining_tokens_instead_of_the_defaults() -> None:
    simulated = SimulatedPaymentGateway(SequentialIdGenerator("ch"), {"tok_stolen": "stolen_card"})

    assert simulated.charge("key-1", eur(500), "tok_stolen") == ChargeDeclined("stolen_card")
    assert simulated.charge("key-2", eur(500), "tok_card_declined") == ChargeApproved("ch-000001")


def test_charge_repeats_first_answer_without_charging_again_when_key_was_already_used() -> None:
    simulated = gateway()
    first = simulated.charge("key-1", eur(20575), "tok_visa")
    declined = simulated.charge("key-2", eur(900), "tok_card_declined")

    assert simulated.charge("key-1", eur(99999), "tok_card_declined") == first
    assert simulated.charge("key-2", eur(900), "tok_visa") == declined
    assert simulated.charged == {"ch-000001": eur(20575)}


def test_refund_records_money_given_back_once_per_key() -> None:
    simulated = gateway()

    simulated.refund("key-r1", "ch-000001", eur(5000))
    simulated.refund("key-r2", "ch-000001", eur(1200))
    simulated.refund("key-r1", "ch-000001", eur(7777))

    assert simulated.refunds == {
        "key-r1": GatewayRefund("ch-000001", eur(5000)),
        "key-r2": GatewayRefund("ch-000001", eur(1200)),
    }
