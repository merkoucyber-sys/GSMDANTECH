document.querySelectorAll(".password-toggle").forEach((button) => {
    button.addEventListener("click", () => {
        const input = button.parentElement.querySelector("input");
        const isPassword = input.type === "password";
        input.type = isPassword ? "text" : "password";
        button.textContent = isPassword ? "Hide" : "Show";
        button.setAttribute("aria-label", isPassword ? "Hide password" : "Show password");
    });
});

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

const paymentStatus = document.querySelector("[data-payment-status]");
if (paymentStatus) {
    const statusUrl = paymentStatus.dataset.statusUrl;
    const successUrl = paymentStatus.dataset.successUrl;
    const provider = paymentStatus.dataset.provider;
    const paymentMessage = document.querySelector("[data-payment-message]");
    const waitingMessages = {
        paypal: "PayPal is confirming your payment. Keep this page open; your wallet will update automatically when confirmation arrives.",
        binance_pay: "Complete the payment in Binance Pay or scan the QR code. Keep this page open while we wait for confirmation.",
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
const categoryFilter = document.querySelector("#category-filter");
if (toolSearch && categoryFilter) {
    const categories = document.querySelectorAll(".tool-category");
    const noResults = document.querySelector("#no-tool-results");
    const query = new URLSearchParams(window.location.search);
    const selectedService = query.get("service");
    if (selectedService === "rentals" || selectedService === "credits" || selectedService === "activations") {
        const heading = document.querySelector(".dashboard-header h1");
        heading.textContent = selectedService === "activations"
            ? "Server Services / activations"
            : selectedService === "credits"
                ? "Buy / recharge credits"
                : "Rent owned tools";
        document.querySelectorAll(".rental-form").forEach((form) => {
            form.hidden = selectedService === "credits" || selectedService === "activations";
        });
        document.querySelectorAll(".credit-buy-form").forEach((form) => {
            form.hidden = selectedService === "rentals";
        });
    }

    const requestedCategory = query.get("category");
    if (requestedCategory) {
        const heading = document.querySelector(".dashboard-header h1");
        let option = Array.from(categoryFilter.options).find(
            (item) => item.value === requestedCategory,
        );
        if (!option) {
            option = document.createElement("option");
            option.value = requestedCategory;
            option.textContent = requestedCategory.replace(/-/g, " ");
            categoryFilter.append(option);
        }
        categoryFilter.value = requestedCategory;
        if (requestedCategory === "server-services") {
            heading.textContent = "Server Services";
        }
    }

    const filterTools = () => {
        const searchQuery = toolSearch.value.trim().toLowerCase();
        const selectedCategory = categoryFilter.value;
        let visibleCount = 0;

        categories.forEach((category) => {
            let categoryCount = 0;
            const categoryMatches = !selectedCategory || category.dataset.toolCategory === selectedCategory;
            category.querySelectorAll(".tool-card").forEach((card) => {
                const text = `${card.dataset.toolName} ${card.dataset.toolDescription}`;
                const matches = categoryMatches && text.includes(searchQuery);
                card.hidden = !matches;
                if (matches) categoryCount += 1;
            });
            category.hidden = categoryCount === 0;
            visibleCount += categoryCount;
        });

        noResults.hidden = visibleCount > 0;
    };

    toolSearch.addEventListener("input", filterTools);
    categoryFilter.addEventListener("change", filterTools);
    filterTools();
}
