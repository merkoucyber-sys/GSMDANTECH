document.querySelectorAll(".password-toggle").forEach((button) => {
    button.addEventListener("click", () => {
        const input = button.parentElement.querySelector("input");
        const isPassword = input.type === "password";
        input.type = isPassword ? "text" : "password";
        button.textContent = isPassword ? "Hide" : "Show";
        button.setAttribute("aria-label", isPassword ? "Hide password" : "Show password");
    });
});

const authThemeToggle = document.querySelector("[data-auth-theme-toggle]");
if (authThemeToggle) {
    const authThemeLabel = authThemeToggle.querySelector("[data-auth-theme-label]");
    const authThemeIcon = authThemeToggle.querySelector("[data-auth-theme-icon]");
    const setAuthTheme = (theme) => {
        const isDark = theme === "dark";
        const themeColor = document.querySelector('meta[name="theme-color"]');
        document.body.dataset.authTheme = isDark ? "dark" : "light";
        document.documentElement.dataset.authTheme = isDark ? "dark" : "light";
        if (themeColor) themeColor.content = isDark ? "#101b20" : "#f0f7f2";
        authThemeToggle.setAttribute("aria-pressed", String(isDark));
        authThemeToggle.setAttribute("aria-label", `Switch to ${isDark ? "light" : "dark"} mode`);
        if (authThemeLabel) authThemeLabel.textContent = isDark ? "Light mode" : "Dark mode";
        if (authThemeIcon) authThemeIcon.textContent = isDark ? "☀" : "☾";
    };
    let savedAuthTheme = "light";
    try {
        savedAuthTheme = window.localStorage.getItem("gsmdantech-auth-theme") || "light";
    } catch (error) {
        console.error("Could not read the saved authentication theme.", error);
    }
    setAuthTheme(savedAuthTheme === "dark" ? "dark" : "light");
    authThemeToggle.addEventListener("click", () => {
        const nextTheme = document.body.dataset.authTheme === "dark" ? "light" : "dark";
        setAuthTheme(nextTheme);
        try {
            window.localStorage.setItem("gsmdantech-auth-theme", nextTheme);
        } catch (error) {
            console.error("Could not save the authentication theme.", error);
        }
    });
}

const copyFeedback = document.querySelector("[data-copy-feedback]");
let copyFeedbackTimer;
document.querySelectorAll(".copy-button[data-copy-value]").forEach((button) => {
    let buttonResetTimer;
    const defaultLabel = button.textContent.trim();
    button.addEventListener("click", async () => {
        const value = button.dataset.copyValue;
        try {
            if (navigator.clipboard && window.isSecureContext) {
                await navigator.clipboard.writeText(value);
            } else {
                const field = document.createElement("textarea");
                field.value = value;
                field.setAttribute("readonly", "");
                field.style.position = "fixed";
                field.style.opacity = "0";
                document.body.append(field);
                field.select();
                const copied = document.execCommand("copy");
                field.remove();
                if (!copied) throw new Error("Clipboard copy failed.");
            }
            button.textContent = "Copied!";
            button.classList.add("is-copied");
            if (copyFeedback) {
                copyFeedback.textContent = `${button.dataset.copyLabel || "Value"} copied successfully.`;
                copyFeedback.classList.remove("is-error");
                copyFeedback.hidden = false;
                if (copyFeedbackTimer) window.clearTimeout(copyFeedbackTimer);
                copyFeedbackTimer = window.setTimeout(() => {
                    copyFeedback.hidden = true;
                }, 2200);
            }
        } catch {
            if (copyFeedback) {
                copyFeedback.textContent = "Could not copy. Please select and copy the value manually.";
                copyFeedback.classList.add("is-error");
                copyFeedback.hidden = false;
                if (copyFeedbackTimer) window.clearTimeout(copyFeedbackTimer);
                copyFeedbackTimer = window.setTimeout(() => {
                    copyFeedback.hidden = true;
                }, 3500);
            }
        }
        if (buttonResetTimer) window.clearTimeout(buttonResetTimer);
        buttonResetTimer = window.setTimeout(() => {
            button.textContent = defaultLabel;
            button.classList.remove("is-copied");
        }, 1800);
    });
});

const menuToggle = document.querySelector(".menu-toggle");
const mainNav = document.querySelector(".main-nav");
if (menuToggle && mainNav) {
    menuToggle.addEventListener("click", () => {
        const open = mainNav.classList.toggle("open");
        menuToggle.setAttribute("aria-expanded", String(open));
    });
}

const sidebarToggle = document.querySelector(".mobile-sidebar-toggle");
const sidebar = document.querySelector(".sidebar");
if (sidebarToggle && sidebar) {
    sidebarToggle.addEventListener("click", () => {
        const open = sidebar.classList.toggle("open");
        sidebarToggle.setAttribute("aria-expanded", String(open));
    });
    sidebar.querySelectorAll("a").forEach((link) => {
        link.addEventListener("click", () => {
            sidebar.classList.remove("open");
            sidebarToggle.setAttribute("aria-expanded", "false");
        });
    });
}

document.querySelectorAll(".credit-buy-form").forEach((form) => {
    const quantity = form.querySelector('input[name="quantity"]');
    const total = form.querySelector(".credit-buy-total");
    if (!quantity || !total) return;
    const creditPrice = Number(form.dataset.creditPrice);
    const currency = form.dataset.currency || "USDT";
    const updateTotal = () => {
        const amount = Number(quantity.value) * creditPrice;
        total.textContent = Number.isFinite(amount) && quantity.value
            ? `Total: ${amount.toFixed(2)} ${currency}`
            : "Enter a quantity to see total";
    };

    quantity.addEventListener("input", updateTotal);
    updateTotal();
});

const paymentOptions = document.querySelectorAll('input[name="provider"]');
const mpesaPhoneField = document.querySelector("[data-mpesa-phone-field]");
if (paymentOptions.length && mpesaPhoneField) {
    const updatePhoneField = () => {
        const selected = document.querySelector('input[name="provider"]:checked');
        mpesaPhoneField.hidden = !selected || selected.value !== "mpesa_stk";
    };
    paymentOptions.forEach((option) => {
        option.addEventListener("change", updatePhoneField);
    });
    updatePhoneField();
}

const depositConversion = document.querySelector("[data-deposit-conversion]");
if (depositConversion) {
    const ratePreview = depositConversion.querySelector("[data-rate-preview]");
    const chargePreview = depositConversion.querySelector("[data-charge-preview]");
    const amountInput = document.querySelector('input[name="amount"]');
    const providerInputs = document.querySelectorAll('input[name="provider"]');
    const rateElements = depositConversion.querySelectorAll("[data-currency]");
    const providerCurrencies = {
        mpesa_stk: "KES",
        mpesa_paybill: "KES",
        flutterwave_card: "KES",
        paypal: "USD",
        binance_pay: "USDT",
    };
    const updateDepositPreview = () => {
        const selected = document.querySelector('input[name="provider"]:checked');
        const currency = selected ? providerCurrencies[selected.value] : null;
        const amount = Number(amountInput && amountInput.value);
        const rateElement = Array.from(rateElements).find(
            (element) => element.dataset.currency === currency,
        );
        if (!currency || !rateElement) {
            depositConversion.hidden = true;
            return;
        }
        depositConversion.hidden = false;
        const rate = Number(rateElement.dataset.rate);
        ratePreview.textContent = `1 USDT = ${rate.toFixed(6)} ${currency}`;
        if (!Number.isFinite(amount) || amount <= 0) {
            chargePreview.textContent = "Enter an amount to see your estimated charge.";
            return;
        }
        const charge = currency === "KES"
            ? Math.round(amount * rate)
            : (amount * rate).toFixed(2);
        chargePreview.textContent = `Estimated charge: ${charge} ${currency}`;
    };
    if (amountInput) amountInput.addEventListener("input", updateDepositPreview);
    providerInputs.forEach((input) => {
        input.addEventListener("change", updateDepositPreview);
    });
    updateDepositPreview();
}

document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
        if (!window.confirm(form.dataset.confirm)) {
            event.preventDefault();
        }
    });
});

const paymentDialogs = document.querySelectorAll("[data-payment-dialog]");
paymentDialogs.forEach((dialog) => {
    dialog.querySelectorAll("[data-dialog-close]").forEach((button) => {
        button.addEventListener("click", () => {
            if (typeof dialog.close === "function") dialog.close();
            else dialog.removeAttribute("open");
        });
    });
    dialog.addEventListener("click", (event) => {
        if (event.target === dialog) {
            if (typeof dialog.close === "function") dialog.close();
            else dialog.removeAttribute("open");
        }
    });
    if (dialog.hasAttribute("data-open-on-load")) {
        if (typeof dialog.showModal === "function") dialog.showModal();
        else dialog.setAttribute("open", "");
    }
});

const openPaymentDialogButton = document.querySelector("[data-open-payment-dialog]");
const paymentMethodDialog = document.querySelector("#payment-method-dialog");
const depositAmountInput = document.querySelector('input[name="amount"]');
if (openPaymentDialogButton && paymentMethodDialog) {
    openPaymentDialogButton.addEventListener("click", () => {
        if (depositAmountInput && !depositAmountInput.reportValidity()) return;
        if (typeof paymentMethodDialog.showModal === "function") {
            paymentMethodDialog.showModal();
        } else {
            paymentMethodDialog.setAttribute("open", "");
        }
    });
}

document.querySelectorAll("[data-payment-qr]").forEach((container) => {
    const image = container.querySelector("img");
    const fallback = container.querySelector("[data-qr-fallback]");
    if (image && fallback) {
        image.addEventListener("error", () => {
            image.hidden = true;
            fallback.hidden = false;
        });
    }
});

document.querySelectorAll("[data-order-dialog-open]").forEach((button) => {
    button.addEventListener("click", () => {
        const dialog = document.getElementById(button.dataset.orderDialogOpen);
        if (dialog && typeof dialog.showModal === "function") dialog.showModal();
        else if (dialog) dialog.setAttribute("open", "");
    });
});
document.querySelectorAll(".order-detail-dialog").forEach((dialog) => {
    dialog.querySelectorAll("[data-order-dialog-close]").forEach((button) => {
        button.addEventListener("click", () => {
            if (typeof dialog.close === "function") dialog.close();
            else dialog.removeAttribute("open");
        });
    });
    dialog.addEventListener("click", (event) => {
        if (event.target === dialog) {
            if (typeof dialog.close === "function") dialog.close();
            else dialog.removeAttribute("open");
        }
    });
});
document.querySelectorAll("[data-order-success-popup]").forEach((dialog) => {
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
});
document.querySelectorAll("[data-low-balance-popup]").forEach((dialog) => {
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
});
const lowBalanceProvider = document.querySelector("#low-balance-provider");
const lowBalancePhone = document.querySelector("#low-balance-phone");
if (lowBalanceProvider && lowBalancePhone) {
    const updateLowBalancePhone = () => {
        lowBalancePhone.required = lowBalanceProvider.value === "mpesa_stk";
    };
    lowBalanceProvider.addEventListener("change", updateLowBalancePhone);
    updateLowBalancePhone();
}

if (document.body.classList.contains("home-page")) {
    const filterForm = document.querySelector("#home-catalog-filter");
    const typeFilter = document.querySelector("#home-tool-type");
    const searchInput = document.querySelector("#home-tool-search");
    const emptyResult = document.querySelector("#home-search-empty");
    const sections = Array.from(document.querySelectorAll(".home-product-section"));
    const supplierSection = document.querySelector(".home-supplier-section");

    const openSelectedOrderDialog = () => {
        const selectedOrderTrigger = document.getElementById(
            window.location.hash.slice(1),
        );
        if (!selectedOrderTrigger || !selectedOrderTrigger.dataset.orderDialogOpen) return;
        const dialog = document.getElementById(
            selectedOrderTrigger.dataset.orderDialogOpen,
        );
        if (dialog && typeof dialog.showModal === "function") dialog.showModal();
        else if (dialog) dialog.setAttribute("open", "");
    };

    const applyHomeFilter = (scrollToCategory) => {
        const selectedType = typeFilter.value;
        const query = searchInput.value.trim().toLowerCase();
        let visibleCount = 0;

        sections.forEach((section) => {
            const isSelectedSection = selectedType === "all"
                || (selectedType === "rentals" && section.id === "rentals")
                || (["activations", "credits"].includes(selectedType)
                    && section.id === "activations");
            const tiles = Array.from(section.querySelectorAll(".home-product-tile"));
            let sectionVisibleCount = 0;

            tiles.forEach((tile) => {
                const categories = (tile.dataset.homeCategories || "")
                    .trim()
                    .split(/\s+/);
                const matchesType = selectedType === "all"
                    || categories.includes(selectedType);
                const searchTarget = (tile.dataset.homeSearch || "")
                    .trim()
                    .toLowerCase();
                const matchesSearch = !query
                    || searchTarget.includes(query);
                tile.hidden = !isSelectedSection || !matchesType || !matchesSearch;
                if (!tile.hidden) {
                    sectionVisibleCount += 1;
                    visibleCount += 1;
                }
            });

            section.hidden = !isSelectedSection
                || (tiles.length > 0 && sectionVisibleCount === 0)
                || (tiles.length === 0 && (selectedType !== "all" || Boolean(query)));
        });

        if (supplierSection) {
            supplierSection.hidden = selectedType !== "all" || Boolean(query);
        }
        if (emptyResult) emptyResult.hidden = visibleCount > 0;

        if (scrollToCategory) {
            const sectionId = selectedType === "all"
                ? "featured"
                : selectedType === "rentals" ? "rentals" : "activations";
            const section = document.getElementById(sectionId);
            if (section && !section.hidden) {
                section.scrollIntoView({ behavior: "smooth", block: "start" });
            }
        }
    };

    const syncHomeCategoryFromHash = () => {
        const hash = window.location.hash.slice(1);
        if (hash === "rentals" || hash.indexOf("rentals-") === 0) {
            typeFilter.value = "rentals";
        } else if (hash === "activations" || hash.indexOf("activations-") === 0) {
            typeFilter.value = "activations";
        } else if (!hash || hash === "featured" || hash === "recent") {
            typeFilter.value = "all";
        }
        applyHomeFilter(false);
    };

    if (filterForm && typeFilter && searchInput) {
        filterForm.addEventListener("submit", (event) => {
            event.preventDefault();
            applyHomeFilter(true);
        });
        searchInput.addEventListener("input", () => applyHomeFilter(false));
        typeFilter.addEventListener("change", () => applyHomeFilter(true));
        window.addEventListener("hashchange", syncHomeCategoryFromHash);
        syncHomeCategoryFromHash();
    }

    openSelectedOrderDialog();
}

const orderSearch = document.querySelector("#order-history-search");
if (orderSearch) {
    const orderRows = document.querySelectorAll("[data-order-row]");
    const emptyResultRow = document.querySelector("[data-order-search-empty]");
    orderSearch.addEventListener("input", () => {
        const query = orderSearch.value.trim().toLowerCase();
        let visibleCount = 0;
        orderRows.forEach((row) => {
            const matches = row.textContent.toLowerCase().includes(query);
            row.hidden = !matches;
            if (matches) visibleCount += 1;
        });
        if (emptyResultRow) emptyResultRow.hidden = visibleCount > 0;
    });
}

const paymentStatus = document.querySelector("[data-payment-status]");
if (paymentStatus) {
    const statusUrl = paymentStatus.dataset.statusUrl;
    const successUrl = paymentStatus.dataset.successUrl;
    const provider = paymentStatus.dataset.provider;
    const paymentMessage = document.querySelector("[data-payment-message]");
    const waitingMessages = {
        paypal: "PayPal is confirming your payment. Keep this page open; your wallet will update automatically when confirmation arrives.",
        binance_pay: "Complete the payment in Binance Pay or scan the QR code. Keep this page open while we wait for confirmation.",
        mpesa_stk: "Approve the payment prompt on your phone. We will update this page when M-Pesa confirms it.",
    };
    const redirectAfterSuccess = () => {
        if (paymentMessage) {
            paymentMessage.textContent =
                "Payment received. Your wallet has been credited. Returning you to your wallet shortly.";
        }
        window.setTimeout(() => window.location.assign(successUrl), 1800);
    };
    let paymentStatusTimer;
    if (paymentStatus.dataset.initialStatus === "completed") {
        redirectAfterSuccess();
    } else if (paymentStatus.dataset.initialStatus === "pending") {
        const checkPayment = async () => {
            try {
                const response = await fetch(statusUrl, {
                    headers: { "Accept": "application/json" },
                    credentials: "same-origin",
                });
                const result = await response.json();
                if (!response.ok) {
                    paymentStatus.textContent = "Checking payment";
                    if (paymentMessage) {
                        paymentMessage.textContent =
                            result.message || "We could not check yet. Please keep this page open; we will try again shortly.";
                    }
                    return;
                }
                if (result.status === "completed") {
                    paymentStatus.textContent = "Payment received";
                    window.clearInterval(paymentStatusTimer);
                    redirectAfterSuccess();
                } else if (result.status === "failed") {
                    paymentStatus.textContent = "Payment failed";
                    if (paymentMessage) {
                        paymentMessage.textContent =
                            "The payment was not confirmed, so no funds were added. You can return to your wallet and try again.";
                    }
                    window.clearInterval(paymentStatusTimer);
                    window.setTimeout(() => window.location.reload(), 1200);
                } else {
                    paymentStatus.textContent = "Waiting for payment";
                    if (paymentMessage) {
                        paymentMessage.textContent = waitingMessages[provider]
                            || "We are waiting for your payment confirmation. Keep this page open.";
                    }
                }
            } catch {
                paymentStatus.textContent = "Checking payment";
                if (paymentMessage) {
                    paymentMessage.textContent =
                        "We could not check yet. Please keep this page open; we will try again shortly.";
                }
            }
        };
        paymentStatusTimer = window.setInterval(checkPayment, 6000);
        checkPayment();
    }
}

const toolSearch = document.querySelector("#tool-search");
const catalogTypeFilter = document.querySelector("#catalog-type-filter");
if (toolSearch && catalogTypeFilter) {
    const categories = document.querySelectorAll(".tool-category");
    const noResults = document.querySelector("#no-tool-results");

    const filterTools = () => {
        const searchQuery = toolSearch.value.trim().toLowerCase();
        const selectedMode = catalogTypeFilter.value;
        const heading = document.querySelector(".dashboard-header h1");
        if (heading) {
            heading.textContent = selectedMode === "rentals"
                ? "Rent"
                : selectedMode === "server-credits"
                    ? "Server & Credits"
                    : "Browse services";
        }
        let visibleCount = 0;

        categories.forEach((category) => {
            let categoryCount = 0;
            category.querySelectorAll(".tool-card").forEach((card) => {
                const text = `${card.dataset.toolName || ""} ${card.dataset.toolDescription || ""}`;
                const matchesMode = selectedMode === "all"
                    || (selectedMode === "server-credits" && card.dataset.serverCredits === "true")
                    || (selectedMode === "rentals" && card.dataset.rentals === "true");
                const matches = matchesMode && text.includes(searchQuery);
                card.hidden = !matches;
                if (matches) {
                    categoryCount += 1;
                    visibleCount += 1;
                }
                card.querySelectorAll(".rental-form").forEach((form) => {
                    form.hidden = selectedMode === "server-credits";
                });
                card.querySelectorAll(".credit-buy-form").forEach((form) => {
                    form.hidden = selectedMode === "rentals";
                });
                card.querySelectorAll(".rental-catalog-info").forEach((element) => {
                    element.hidden = selectedMode === "server-credits";
                });
                card.querySelectorAll(".credit-catalog-info").forEach((element) => {
                    element.hidden = selectedMode === "rentals";
                });
            });
            category.hidden = categoryCount === 0;
            const countLabel = category.querySelector(".tool-category-heading span");
            if (countLabel) {
                countLabel.textContent = `${categoryCount} ${categoryCount === 1 ? "service" : "services"}`;
            }
        });

        noResults.hidden = visibleCount > 0;
    };

    toolSearch.addEventListener("input", filterTools);
    catalogTypeFilter.addEventListener("change", filterTools);
    filterTools();
}
