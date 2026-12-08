const store = document.querySelector("[data-games-endpoint]");

if (store) {
  const filters = document.getElementById("category-filters");
  const allGrid = document.getElementById("all-game-grid");
  const recentGrid = document.querySelector("[data-recent-grid]");
  const spotlight = document.querySelector(".store-spotlight");
  const errorMessage = document.getElementById("store-error");
  const initialEmpty = document.querySelector("[data-store-no-games]");
  let games = [];

  function categoryIcon(categoryName) {
    const icons = {
      action: "⚔️",
      adventure: "🧭",
      casual: "🎮",
      indie: "💡",
      puzzle: "🧩",
      racing: "🏎️",
      "role-playing": "🎭",
      simulation: "🏗️",
      sports: "🏆",
      strategy: "♟️",
    };
    const name = categoryName.trim().toLowerCase();
    return icons[name] || (name === "role play" || name === "role playing" || name === "rpg" ? "🎭" : "✦");
  }

  function makeElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function detailUrl(gameId) {
    return store.dataset.gameDetailTemplate.replace(/0\/?$/, `${gameId}/`);
  }

  function addCover(container, game, imageClass) {
    const image = makeElement("img", imageClass);
    image.alt = `${game.title} cover art`;
    image.loading = "lazy";
    image.addEventListener("error", () => {
      image.hidden = true;
      const placeholder = container.querySelector(".cover-placeholder");
      if (placeholder) placeholder.hidden = false;
    }, { once: true });

    const placeholder = makeElement("div", "cover-placeholder", game.title.slice(0, 1).toUpperCase());
    placeholder.setAttribute("aria-hidden", "true");
    placeholder.hidden = Boolean(game.cover_image);
    container.append(image, placeholder);
    if (game.cover_image) image.src = game.cover_image;
  }

  function setCardPrice(element, game) {
    if (window.TILCurrency) {
      window.TILCurrency.setPrice(element, game);
    } else {
      element.textContent = Number(game.price) === 0 ? "Free" : game.price;
    }
  }

  function makeCard(game) {
    const card = makeElement("article", "game-card");
    card.dataset.categories = (game.categories || []).map((category) => category.id).join(",");

    const link = makeElement("a", "game-card-link");
    link.href = detailUrl(game.id);
    link.setAttribute("aria-label", `View ${game.title}`);

    const art = makeElement("div", "game-card-art");
    addCover(art, game, "");
    card.dataset.gameId = game.id;
    const price = makeElement("span", "game-price");
    setCardPrice(price, game);
    art.append(price);

    const copy = makeElement("div", "game-card-copy");
    copy.append(makeElement("h3", "", game.title));
    const words = game.description.trim().split(/\s+/);
    copy.append(makeElement("p", "", words.length > 18 ? `${words.slice(0, 18).join(" ")}…` : game.description));

    const categories = (game.categories || []).slice(0, 2);
    if (categories.length) {
      const tags = makeElement("ul", "game-tags");
      tags.setAttribute("aria-label", "Categories");
      categories.forEach((category) => tags.append(makeElement("li", "", category.name)));
      copy.append(tags);
    }

    const prompt = makeElement("span", "game-card-prompt", "View game →");
    prompt.setAttribute("aria-hidden", "true");
    copy.append(prompt);
    link.append(art, copy);
    card.append(link);
    return card;
  }

  async function getAllPages(endpoint) {
    const values = [];
    let next = endpoint;
    while (next) {
      const response = await TILApi.get(next);
      if (!response.ok) throw new Error(response.error);
      const page = response.data;
      values.push(...(Array.isArray(page) ? page : page.results || []));
      next = Array.isArray(page) ? null : page.next;
    }
    return values;
  }

  function addCategoryFilters(categories) {
    categories.forEach((category) => {
      const button = makeElement("button", "category-button");
      button.type = "button";
      button.dataset.category = String(category.id);
      button.setAttribute("aria-pressed", "false");
      button.append(
        makeElement("span", "category-button-icon", categoryIcon(category.name)),
        makeElement("span", "", category.name),
      );
      button.firstElementChild.setAttribute("aria-hidden", "true");
      filters.append(button);
    });
  }

  function renderSpotlight(game) {
    spotlight.dataset.categories = (game.categories || []).map((category) => category.id).join(",");
    const title = spotlight.querySelector("[data-spotlight-title]");
    title.textContent = game.title;
    title.classList.toggle("spotlight-title--normal", game.title === "Night Circuit");
    const description = game.description.trim().split(/\s+/);
    spotlight.querySelector("[data-spotlight-description]").textContent =
      description.length > 28 ? `${description.slice(0, 28).join(" ")}…` : game.description;
    const image = spotlight.querySelector("[data-spotlight-image]");
    const placeholder = spotlight.querySelector(".cover-placeholder");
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
    spotlight.hidden = false;
  }

  function applyFilter(selectedCategory) {
    filters.querySelectorAll("[data-category]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.category === selectedCategory));
    });

    document.querySelectorAll("#all-game-grid .game-card, .game-grid--recent .game-card").forEach((card) => {
      const categoryIds = card.dataset.categories.split(",").filter(Boolean);
      card.hidden = selectedCategory !== "all" && !categoryIds.includes(selectedCategory);
    });

    if (spotlight) {
      const categoryIds = spotlight.dataset.categories.split(",").filter(Boolean);
      spotlight.hidden = selectedCategory !== "all" && !categoryIds.includes(selectedCategory);
    }

    const visibleCards = allGrid.querySelectorAll(".game-card:not([hidden])").length;
    document.getElementById("store-empty").hidden = visibleCards > 0;
  }

  filters.addEventListener("click", (event) => {
    const button = event.target.closest("[data-category]");
    if (button) applyFilter(button.dataset.category);
  });

  // A sale started or ended: re-read the prices and update every card in place.
  document.addEventListener("til:sale", async () => {
    try {
      const fresh = await getAllPages(store.dataset.gamesEndpoint);
      fresh.forEach((game) => {
        document.querySelectorAll(`.game-card[data-game-id="${game.id}"] .game-price`)
          .forEach((element) => setCardPrice(element, game));
      });
    } catch (error) {
      // Prices refresh on the next page load instead.
    }
  });

  async function initializeStore() {
    try {
      const allGames = await getAllPages(store.dataset.gamesEndpoint);
      games = allGames.filter((game) => game.is_published);
      document.querySelector("[data-store-count]").textContent =
        `${games.length} ${games.length === 1 ? "game" : "games"} in the collection`;
      document.querySelector("[data-collection-count]").textContent = `${games.length} titles`;

      if (games.length === 0) {
        initialEmpty.hidden = false;
        return;
      }

      const categories = new Map();
      games.forEach((game) => {
        (game.categories || []).forEach((category) => categories.set(category.id, category));
      });
      addCategoryFilters([...categories.values()]);
      renderSpotlight(games[0]);
      games.slice(0, 4).forEach((game) => recentGrid.append(makeCard(game)));
      games.forEach((game) => allGrid.append(makeCard(game)));
      document.querySelector(".recent-shelf").hidden = false;
      document.querySelector(".all-games-shelf").hidden = false;
      applyFilter("all");
      if (window.TILCurrency) window.TILCurrency.apply(document.querySelector(".store-page"));
    } catch (error) {
      errorMessage.textContent = `The game store could not be loaded: ${error.message}`;
      errorMessage.hidden = false;
      document.querySelector("[data-store-count]").textContent = "Games are unavailable";
    }
  }

  initializeStore();
}
