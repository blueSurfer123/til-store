const detailCard = document.querySelector("[data-game-detail]");
const detailError = document.querySelector("[data-detail-error]");
const gameStatus = document.querySelector("[data-game-status]");

function showDetailError(message) {
  detailError.textContent = message;
  detailError.hidden = false;
}

function setCover(image, placeholder, game) {
  image.alt = `${game.title} cover art`;
  image.addEventListener("error", () => {
    image.hidden = true;
    placeholder.hidden = false;
  }, { once: true });

  if (game.cover_image) {
    image.src = game.cover_image;
    image.hidden = false;
    placeholder.hidden = true;
  } else {
    image.hidden = true;
    placeholder.textContent = game.title.slice(0, 1).toUpperCase();
    placeholder.hidden = false;
  }
}

function showRegistrationPrompt() {
  const registerLink = document.createElement("a");
  registerLink.href = detailCard.querySelector("[data-game-actions]").dataset.registerUrl;
  registerLink.textContent = "create an account";

  const loginLink = document.createElement("a");
  loginLink.href = detailCard.querySelector("[data-game-actions]").dataset.loginUrl;
  loginLink.textContent = "sign in";

  gameStatus.replaceChildren(
    "Please ",
    registerLink,
    " or ",
    loginLink,
    " to add games to your cart or purchase them.",
  );
}

function showPrice(element, game) {
  if (window.TILCurrency) {
    window.TILCurrency.setPrice(element, game);
  } else {
    element.dataset.price = game.price;
    element.textContent = game.price;
  }
}

// A sale started or ended: re-read the game and update just the price.
document.addEventListener("til:sale", async () => {
  if (!detailCard || detailCard.hidden) return;
  const response = await TILApi.get(
    `${detailCard.dataset.gameEndpoint}${detailCard.dataset.gameId}/`,
  );
  if (response.ok) showPrice(detailCard.querySelector(".game-detail-price"), response.data);
});

async function loadGame() {
  const response = await TILApi.get(
    `${detailCard.dataset.gameEndpoint}${detailCard.dataset.gameId}/`,
  );
  if (!response.ok) {
    showDetailError(response.error);
    return;
  }

  const game = response.data;
  if (!game.is_published) {
    showDetailError("This game is not available in the store.");
    return;
  }

  detailCard.querySelector("[data-detail-title]").textContent = game.title;
  document.title = `${game.title} | Game Store`;
  detailCard.querySelector("[data-detail-description]").textContent = game.description;
  const price = detailCard.querySelector("[data-price]");
  showPrice(price, game);
  const categories = detailCard.querySelector("[data-detail-categories]");
  (game.categories || []).forEach((category) => {
    const tag = document.createElement("li");
    tag.textContent = category.name;
    categories.append(tag);
  });

  setCover(
    detailCard.querySelector("[data-detail-image]"),
    detailCard.querySelector(".cover-placeholder"),
    game,
  );
  detailCard.hidden = false;
  detailCard.style.display = "";
  if (window.TILCurrency) window.TILCurrency.apply(detailCard);

  if (game.owned) {
    // Neither buying again nor adding to the cart makes sense for an owned game.
    detailCard.querySelectorAll("[data-game-action]").forEach((action) => { action.disabled = true; });
    gameStatus.textContent = "You already own this game.";
  }
}

if (detailCard && detailError && gameStatus) {
  detailCard.style.display = "none";
  loadGame().catch(() => {
    showDetailError("Could not load this game. Please try again.");
  });

  const gameActions = detailCard.querySelector("[data-game-actions]");
  const buyPanel = detailCard.querySelector("[data-buy-payment]");
  const buyCard = detailCard.querySelector("[data-buy-card]");
  const buyPay = detailCard.querySelector("[data-buy-pay]");
  const buyCancel = detailCard.querySelector("[data-buy-cancel]");

  // Buy now opens the same Stripe card screen the cart uses, but for this one game.
  // Stripe loads only when a publishable key is set; without one we fall back to the
  // mock charge, like the cart does.
  const stripeKey = gameActions.dataset.stripeKey;
  const stripe = (stripeKey && window.Stripe) ? window.Stripe(stripeKey) : null;
  let cardElement = null;
  let pendingClientSecret = null;
  let pendingIntentId = null;
  let pendingOrderId = null;

  function orderUrl(template, id) {
    return template.replace(/\/0(?=\/|$)/, "/" + id);
  }

  function markOwned() {
    detailCard.querySelectorAll("[data-game-action]").forEach((action) => { action.disabled = true; });
  }

  function closeBuyPayment() {
    buyPanel.hidden = true;
    if (cardElement) { cardElement.destroy(); cardElement = null; }
    buyCard.replaceChildren();
    pendingClientSecret = null;
    pendingIntentId = null;
    pendingOrderId = null;
    buyPay.disabled = false;
    buyPay.textContent = "Pay now";
  }

  function openBuyPayment(clientSecret) {
    pendingClientSecret = clientSecret;
    const elements = stripe.elements();
    cardElement = elements.create("card", { hidePostalCode: true });
    buyPay.disabled = true;
    cardElement.mount(buyCard);
    cardElement.on("change", (event) => {
      buyPay.disabled = !event.complete;
      gameStatus.textContent = event.error ? event.error.message : "";
    });
    buyPanel.hidden = false;
  }

  // fulfil the order against the (paid, or free/mock) intent
  async function payOrder(orderId, intentId) {
    const payment = await TILApi.post(
      orderUrl(gameActions.dataset.orderPayTemplate, orderId),
      { payment_intent_id: intentId },
    );
    if (!payment.ok) { gameStatus.textContent = payment.error; return; }
    if (payment.data.status !== "completed") {
      gameStatus.textContent = "Payment failed. Please try again.";
      return;
    }
    closeBuyPayment();
    gameStatus.textContent = "Purchase complete. The game is now in your library.";
    markOwned();
  }

  buyCancel.addEventListener("click", () => {
    closeBuyPayment();
    gameStatus.textContent = "";
  });

  buyPay.addEventListener("click", async () => {
    if (!cardElement || !pendingIntentId) return;
    // capture the ids before the await: a succeeded charge must still be fulfilled even
    // if the panel state is cleared meanwhile, so the card is never charged without the
    // game being granted. Cancel is disabled while paying so it can't clear them mid-flight.
    const orderId = pendingOrderId;
    const intentId = pendingIntentId;
    const clientSecret = pendingClientSecret;
    buyPay.disabled = true;
    buyCancel.disabled = true;
    buyPay.textContent = "Paying…";
    try {
      const confirmation = await stripe.confirmCardPayment(
        clientSecret,
        { payment_method: { card: cardElement } },
      );
      if (confirmation.error) {
        gameStatus.textContent = confirmation.error.message || "Payment could not be completed.";
        return;
      }
      // manual capture: the browser only authorises the card, so confirmCardPayment resolves
      // "requires_capture" - the server captures in payOrder. An older auto-capture intent
      // resolves "succeeded". Both mean the hold is good; anything else has no money on it.
      if (!confirmation.paymentIntent
          || !["succeeded", "requires_capture"].includes(confirmation.paymentIntent.status)
          || confirmation.paymentIntent.id !== intentId) {
        gameStatus.textContent = "Payment has not completed. Please try again.";
        return;
      }
      await payOrder(orderId, confirmation.paymentIntent.id);
    } catch {
      gameStatus.textContent = "Payment could not be completed. Please try again.";
    } finally {
      buyPay.disabled = false;
      buyCancel.disabled = false;
      buyPay.textContent = "Pay now";
    }
  });

  detailCard.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-game-action]");
    if (!button || button.disabled) return;

    const gameId = detailCard.dataset.gameId;
    if (gameActions.dataset.authenticated !== "true") {
      showRegistrationPrompt();
      return;
    }

    if (button.dataset.gameAction === "cart") {
      button.disabled = true;
      gameStatus.textContent = "Adding to your cart…";
      const added = await TILApi.post(gameActions.dataset.cartEndpoint, { game_id: Number(gameId) });
      button.disabled = false;
      if (!added.ok) {
        // e.g. "This game is already in your cart." or "You already own this game."
        gameStatus.textContent = added.error;
        return;
      }
      const cartLink = document.createElement("a");
      cartLink.href = gameActions.dataset.cartUrl;
      cartLink.textContent = "View cart";
      gameStatus.replaceChildren("Added to your cart. ", cartLink);
      return;
    }

    // buy now: create the order, open a payment intent for it, then take the card
    button.disabled = true;
    closeBuyPayment();   // tear down any card panel left open from a previous click
    gameStatus.textContent = "Creating your order…";
    try {
      const order = await TILApi.post(gameActions.dataset.ordersEndpoint, { game: Number(gameId) });
      if (!order.ok) { gameStatus.textContent = order.error; return; }
      const orderId = order.data.id;
      pendingOrderId = orderId;

      const intent = await TILApi.post(orderUrl(gameActions.dataset.orderIntentTemplate, orderId));
      if (!intent.ok) { gameStatus.textContent = intent.error; return; }

      // free game or no real stripe: skip the card screen and fulfil directly
      if (intent.data.free || !stripe || !intent.data.client_secret
          || intent.data.payment_intent_id === "mock_provider") {
        await payOrder(orderId, intent.data.payment_intent_id);
        return;
      }

      pendingIntentId = intent.data.payment_intent_id;
      gameStatus.textContent = "Enter your card to complete the purchase.";
      openBuyPayment(intent.data.client_secret);
    } catch {
      gameStatus.textContent = "Could not start the purchase. Please try again.";
    } finally {
      button.disabled = false;
    }
  });
}
