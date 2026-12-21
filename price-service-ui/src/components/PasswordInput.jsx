import { Eye, EyeOff } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";

// Shared by every password field in the app (login, register, profile's
// change-password form, MFA enroll/disable) so the show/hide toggle only
// has to be built once. The <input> stays the label's first labelable
// descendant (before the toggle button), so `getByLabelText` in existing
// tests keeps resolving to the input, not the button.
export default function PasswordInput({
  label,
  value,
  onChange,
  required = false,
  minLength = undefined,
  autoFocus = false,
  className = "auth-field",
}) {
  const { t } = useTranslation();
  const [visible, setVisible] = useState(false);

  return (
    <label className={className}>
      <span>{label}</span>
      <span className="password-field">
        <input
          type={visible ? "text" : "password"}
          className="search-input"
          value={value}
          onChange={onChange}
          required={required}
          minLength={minLength}
          autoFocus={autoFocus}
        />
        <button
          type="button"
          className="password-toggle"
          onClick={() => setVisible((wasVisible) => !wasVisible)}
          aria-label={
            visible ? t("passwordInput.hide") : t("passwordInput.show")
          }
          aria-pressed={visible}
        >
          {visible ? <EyeOff size={16} /> : <Eye size={16} />}
        </button>
      </span>
    </label>
  );
}
