package tuya

import (
	"slices"
	"testing"

	"aventbridge/internal/state"
)

func TestSign(t *testing.T) {
	if !slices.IsSorted(signedParams) {
		t.Fatal("the parameters have to be in order")
	}
	// The integration tests the same request against the same value.
	got := Sign(map[string]string{
		"a": "tuya.m.device.get", "v": "1.0", "time": "1767225600", "sid": "",
		"postData": `{"devId": "x"}`, "nd": "1", "clientId": "app", "chKey": "ch",
		"lang": "en_US", "sdkVersion": "6",
	}, "k_1_2_3")
	if want := "93079374013f04372f2783c3c2e08ca348812ec7a3bbbe909c702f96086ef9be"; got != want {
		t.Fatalf("%s, want %s", got, want)
	}
}

func TestCredentials(t *testing.T) {
	// Computed with the functions of aventproxy.
	username, password, clientID := credentials(state.Cloud{
		AppKey: "app", ChKey: "ch", SigningKey: "com.example_a_b_c", PhoneID: "phone",
		UID: "uid", SID: "sid", Ecode: "ecode", PartnerIdentity: "partner",
	})
	if username != "partner_v1_app_ch_mb_sidc40d08b4ceff90ab" || password != "6407f3175d8e0602" || clientID != "com.example_mb_phone_29b0fc4a145e8c0c8622c7f04756beb8_DEFAULT" {
		t.Fatal(username, password, clientID)
	}
}

func TestStreamType(t *testing.T) {
	for skill, want := range map[string]int{
		"":     1,
		"junk": 1,
		`{"videos":[{"streamType":4,"codecType":2,"width":640,"height":360},{"streamType":2,"codecType":2,"width":1920,"height":1080}]}`: 2,
	} {
		config := RTCConfig{Skill: skill}
		if got, err := config.StreamType(); err != nil || got != want {
			t.Errorf("%s: %d %v", skill, got, err)
		}
	}
	config := RTCConfig{Skill: `{"videos":[{"streamType":2,"codecType":4,"width":1920,"height":1080}]}`}
	if _, err := config.StreamType(); err == nil {
		t.Error("H.265 accepted")
	}
}
