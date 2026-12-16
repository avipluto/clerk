"""The demo store's help centre: 20 short articles, written by the store.

`answer` is the only text Clerk ever sends a customer from an article: one or two sentences the
store approved. `body` is what gets embedded for search. Policy (what Clerk may *do*) lives in
policy.py, never here: an article can answer a question, it can't authorise an action.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Doc:
    slug: str
    title: str
    body: str
    answer: str


DOCS: list[Doc] = [
    Doc("returns-window", "How long do I have to return something?",
        "Returns, return window, send back, how many days to return an item, unworn, unused, original packaging, "
        "return period after delivery.",
        "You can return any unused item within 30 days of delivery, in its original packaging."),
    Doc("return-how", "How do I start a return?",
        "Start a return, return label, how to send an item back, drop off, courier pickup, return process steps.",
        "Reply to this message with the order number and the items you'd like to return, and we'll email you a "
        "free return label."),
    Doc("refund-time", "How long do refunds take?",
        "Refund timing, when will I get my money back, how long until the refund shows, bank processing days.",
        "Refunds go back to the card you paid with. Banks usually show them within 5–10 business days."),
    Doc("refund-method", "Can I get a refund to a different card or as cash?",
        "Refund to another card, different payment method, cash refund, bank transfer, PayPal, store credit option.",
        "Refunds can only go back to the original card used for the order. We can't send them to a different card "
        "or account."),
    Doc("shipping-times", "How long does shipping take?",
        "Shipping time, delivery time, how many days to deliver, dispatch, when will my order ship, standard delivery.",
        "Orders ship within 1–2 days and usually arrive 3–6 days after you order."),
    Doc("international", "Do you ship internationally?",
        "International shipping, ship abroad, overseas, other countries, Canada, United States, Europe, India, Japan, "
        "Australia, customs.",
        "We ship to the UK, EU, US, Canada, India, Japan and Australia. Customs fees, if any, are paid on delivery."),
    Doc("shipping-cost", "How much is shipping?",
        "Shipping cost, delivery fee, free shipping threshold, postage price, how much to deliver.",
        "Shipping is free on orders over $50. Below that it's a flat $4.90."),
    Doc("cancel", "Can I cancel my order?",
        "Cancel order, cancellation, stop my order, changed my mind before it ships.",
        "You can cancel any order that hasn't shipped yet, and the payment is voided. Once it has shipped, you can "
        "return it instead."),
    Doc("change-address", "Can I change my delivery address?",
        "Change address, wrong address, update shipping address, deliver somewhere else, moved house.",
        "You can change the address until the order ships. Just reply with the order number and the new address."),
    Doc("damaged", "My item arrived damaged. What do I do?",
        "Damaged item, broken, arrived cracked, smashed, defective on arrival, faulty, photos of damage.",
        "Sorry about that! Reply within 14 days of delivery with the order number, and we'll refund or replace it."),
    Doc("missing-item", "An item is missing from my parcel",
        "Missing item, not in the box, incomplete order, parcel short, only part of my order arrived.",
        "Some orders ship in more than one parcel. If an item is still missing a day after the last delivery, reply "
        "with the order number and we'll look into it."),
    Doc("double-charge", "I was charged twice",
        "Charged twice, double charge, duplicate payment, two charges on my statement, billed twice.",
        "Reply with the order number. If we find a duplicate charge, we refund it to your card."),
    Doc("payment-methods", "Which payment methods do you accept?",
        "Payment methods, pay with, credit card, debit card, Visa, Mastercard, Amex, PayPal, Apple Pay.",
        "We accept Visa, Mastercard, American Express, PayPal and Apple Pay."),
    Doc("track", "How do I track my order?",
        "Track order, tracking number, courier tracking link, where is my parcel, shipment status.",
        "Once your order ships we email you the carrier and a tracking number. You can also just ask us here."),
    Doc("sizes", "How do your sizes fit?",
        "Size guide, sizing, fit, true to size, measurements, size chart, shoe size, small or large.",
        "Our clothes and shoes are true to size. Each product page has a size chart with measurements."),
    Doc("exchange", "Can I exchange an item for a different size?",
        "Exchange, swap size, different colour, replace with another size.",
        "We don't do direct exchanges. Return the item for a refund and place a new order for the size you want."),
    Doc("warranty", "Is there a warranty?",
        "Warranty, guarantee, defect after use, stopped working, repair, how long is the warranty.",
        "Headlamps, backpacks and jackets have a 1-year warranty against manufacturing defects."),
    Doc("gift", "Do you offer gift wrapping or gift receipts?",
        "Gift wrap, gift receipt, present, send as a gift, gift message, hide the price.",
        "We don't offer gift wrapping yet, but we never put prices on the packing slip."),
    Doc("contact", "How do I reach a person?",
        "Talk to a human, speak to someone, phone number, call, live agent, contact support.",
        "Just reply here and ask for a person. A teammate answers within one business day."),
    Doc("account-data", "How do I delete my account or data?",
        "Delete account, remove my data, privacy, GDPR, personal information, close account.",
        "Reply from the email on your account and ask us to delete it. We'll confirm within 7 days."),
]
